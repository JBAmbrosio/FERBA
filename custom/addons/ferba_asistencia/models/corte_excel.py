# -*- coding: utf-8 -*-
"""El cierre de la semana en Excel (pedido de Jennifer, RH, 16-dic-2026).

Tres hojas:
- Resumen: lo mismo que el impreso "Cierre de asistencia" (un renglon por
  empleado con sus totales y la linea de firma).
- Por dia: la tabla persona x dia de la pantalla «Corte de la semana».
- Marcas: cada entrada y salida de la semana.

Las horas se escriben como NUMERO (no como texto) para que se puedan sumar:
en Por dia y Marcas como hora de Excel ([h]:mm), en Resumen con un decimal
como en el impreso. Sin Odoo: recibe un dict ya armado y devuelve los bytes.
"""

import io

import xlsxwriter

VERDE = '#E8F5E9'
AMBAR = '#FFF4D6'
ROJO = '#FDE2E1'
AZUL = '#E3F0FB'
LILA = '#EDE7F6'
GRIS = '#F2F2F2'
ENCABEZADO = '#DDE3EA'

LEYENDA = [
    ('F', 'falta', ROJO),
    ('J', 'justificada', AZUL),
    ('P', 'permiso', AZUL),
    ('SG', 'permiso sin goce de sueldo (no se paga)', LILA),
    ('!', 'por revisar', AMBAR),
    ('–', 'no checó', GRIS),
    ('6:10', 'jornada corta (fondo ámbar)', AMBAR),
    ('·', 'descanso', GRIS),
    ('8:00', 'con nota: llegó antes de su hora (lo que no autorizó RH no cuenta)', '#FFFFFF'),
]


def _hora_excel(h):
    """Horas -> fraccion de dia de Excel, redondeada al minuto como en la pantalla
    (sin redondear, 10.8333 h se veia 10:49 donde la pantalla dice 10:50)."""
    return round((h or 0.0) * 60) / 1440.0


def construir_xlsx(d):
    salida = io.BytesIO()
    wb = xlsxwriter.Workbook(salida, {'in_memory': True})
    wb.set_properties({'title': 'Cierre de asistencia - %s' % d['periodo'], 'company': d['empresa']})

    base = {'font_name': 'Calibri', 'font_size': 10, 'valign': 'vcenter'}

    def fmt(**kw):
        return wb.add_format(dict(base, **kw))

    f_emp = fmt(bold=True, font_size=12)
    f_tit = fmt(bold=True, font_size=16)
    f_sub = fmt(font_color='#555555', font_size=11)
    f_txt = fmt()
    f_neg = fmt(bold=True)
    f_head = fmt(bold=True, bg_color=ENCABEZADO, border=1, text_wrap=True, align='center')
    f_head_izq = fmt(bold=True, bg_color=ENCABEZADO, border=1, text_wrap=True)
    f_celda = fmt(border=1)
    f_ent = fmt(border=1, align='right', num_format='0')
    f_dec = fmt(border=1, align='right', num_format='0.0')
    f_pct = fmt(num_format='0.0%', bold=True, align='left')
    f_int_izq = fmt(bold=True, align='left', num_format='0')
    f_firma = fmt(top=1, align='center')
    f_fecha = fmt(border=1, num_format='dd/mm/yyyy', align='center')
    f_hora = fmt(border=1, num_format='hh:mm', align='center')
    f_hora_otro = fmt(border=1, num_format='dd/mm hh:mm', align='center')
    f_horas = fmt(border=1, num_format='[h]:mm', align='center')
    f_horas_tot = fmt(border=1, num_format='[h]:mm', align='center', bold=True)
    f_centro = fmt(border=1, align='center')
    f_nota = fmt(font_color='#555555', italic=True)
    celdas_fmt = {
        'ok': fmt(border=1, num_format='[h]:mm', align='center'),
        'corta': fmt(border=1, num_format='[h]:mm', align='center', bg_color=AMBAR),
        'falta': fmt(border=1, align='center', bold=True, bg_color=ROJO),
        'just': fmt(border=1, align='center', bold=True, bg_color=AZUL),
        'singoce': fmt(border=1, align='center', bold=True, bg_color=LILA),
        'pend': fmt(border=1, align='center', bold=True, bg_color=AMBAR),
        'aus': fmt(border=1, align='center', bg_color=GRIS),
        'off': fmt(border=1, align='center', font_color='#888888', bg_color=GRIS),
        'fut': fmt(border=1),
    }

    # ------------------------------------------------------------ Resumen
    ws = wb.add_worksheet('Resumen')
    ws.hide_gridlines(2)
    ws.set_landscape()
    ws.set_paper(9)  # A4
    ws.fit_to_pages(1, 0)
    ws.set_column(0, 0, 38)
    ws.set_column(1, 9, 11)
    ws.write(0, 0, d['empresa'], f_emp)
    ws.write(1, 0, 'Cierre de asistencia', f_tit)
    ws.write(2, 0, d['periodo'], f_sub)
    ws.write(3, 0, '%s · %s' % (d['rango'], d['aprobada']), f_txt)
    r = d['resumen']
    ws.write(5, 0, 'Días laborables:', f_neg)
    ws.write_number(5, 1, r['laborables'], f_int_izq)
    ws.write(5, 2, 'Ausencias:', f_neg)
    ws.write_number(5, 3, r['ausencias'], f_int_izq)
    ws.write(5, 4, 'Incompletos:', f_neg)
    ws.write_number(5, 5, r['incompletos'], f_int_izq)
    ws.write(5, 6, 'Cumplimiento:', f_neg)
    ws.write_number(5, 7, (r['cumplimiento'] or 0.0) / 100.0, f_pct)

    dias_cols = ['laborables', 'trabajados', 'ausentes', 'incompletos', 'permisos', 'sin_goce']
    horas_cols = ['h_trab', 'h_esp', 'extra']
    cols = ['Empleado', 'Laborables', 'Trabajados', 'Ausencias', 'Incompletos', 'Permisos',
            'Sin goce', 'H. trab.', 'H. esp.', 'Extra', 'Antes de su hora (no cuenta)']
    col_antes = len(cols) - 1
    fila0 = 7
    ws.set_row(fila0, 28)
    ws.set_column(col_antes, col_antes, 14)
    for c, t in enumerate(cols):
        ws.write(fila0, c, t, f_head_izq if c == 0 else f_head)
    fila = fila0 + 1
    for e in d['empleados']:
        ws.write(fila, 0, e['empleado'], f_celda)
        for c, k in enumerate(dias_cols, 1):
            ws.write_number(fila, c, e.get(k, 0), f_ent)
        for c, k in enumerate(horas_cols, 1 + len(dias_cols)):
            ws.write_number(fila, c, round(e[k], 1), f_dec)
        if e.get('h_antes'):
            ws.write_number(fila, col_antes, round(e['h_antes'], 1), f_dec)
        else:
            ws.write_blank(fila, col_antes, None, f_dec)
        fila += 1
    ws.repeat_rows(fila0)
    fila += 1
    ws.write(fila, 0, 'Las horas cuentan desde la hora de entrada de su horario. Lo que checó antes '
                      'de esa hora no cuenta, salvo lo que RH autorizó.', f_nota)
    fila += 1
    ws.write(fila, 0, 'Sin goce: días de permiso aprobado sin goce de sueldo. No se pagan y no son falta.',
             f_nota)
    fila += 2
    ws.merge_range(fila, 6, fila, 9, 'Revisó y autorizó (RH / Contabilidad)', f_firma)

    # ------------------------------------------------------------ Por dia
    ws = wb.add_worksheet('Por día')
    ws.hide_gridlines(2)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    n = len(d['dias'])
    ws.set_column(0, 0, 38)
    ws.set_column(1, n, 9)
    ws.set_column(n + 1, n + 2, 9)
    ws.write(0, 0, d['empresa'], f_emp)
    ws.write(1, 0, d['titulo_semana'], f_tit)
    ws.write(2, 0, '%s · %s' % (d['periodo'], d['aprobada']), f_sub)
    fila0 = 4
    ws.write(fila0, 0, 'Empleado', f_head_izq)
    for c, t in enumerate(d['dias'], 1):
        ws.write(fila0, c, t, f_head)
    ws.write(fila0, n + 1, 'Total', f_head)
    ws.write(fila0, n + 2, 'Faltas', f_head)
    fila = fila0 + 1
    for f in d['filas']:
        ws.write(fila, 0, f['empleado'], f_celda)
        for c, celda in enumerate(f['celdas'], 1):
            cls = celda.get('cls') or 'fut'
            formato = celdas_fmt.get(cls, f_celda)
            if cls in ('ok', 'corta') and celda.get('h') is not None:
                ws.write_number(fila, c, _hora_excel(celda['h']), formato)
            else:
                ws.write_string(fila, c, celda.get('txt') or '', formato)
            if celda.get('antes'):
                ws.write_comment(fila, c, celda['antes']['nota'])
            elif celda.get('title') and cls == 'just':
                ws.write_comment(fila, c, celda['title'])
        ws.write_number(fila, n + 1, _hora_excel(f.get('total_h')), f_horas_tot)
        ws.write_number(fila, n + 2, f.get('faltas') or 0, f_centro)
        fila += 1
    ws.freeze_panes(fila0 + 1, 1)
    ws.repeat_rows(fila0)
    fila += 1
    for txt, que, color in LEYENDA:
        ws.write(fila, 1, txt, fmt(border=1, align='center', bold=True, bg_color=color))
        ws.write(fila, 2, que, f_txt)
        fila += 1

    # ------------------------------------------------------------ Marcas
    ws = wb.add_worksheet('Marcas')
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.set_column(0, 0, 38)
    ws.set_column(1, 1, 12)
    ws.set_column(2, 2, 6)
    ws.set_column(3, 4, 12)
    ws.set_column(5, 5, 9)
    cols = ['Empleado', 'Fecha', 'Día', 'Entrada', 'Salida', 'Horas']
    for c, t in enumerate(cols):
        ws.write(0, c, t, f_head_izq if c == 0 else f_head)
    fila = 1
    for m in d['marcas']:
        ws.write(fila, 0, m['empleado'], f_celda)
        ws.write_datetime(fila, 1, m['fecha'], f_fecha)
        ws.write(fila, 2, m['dia'], f_centro)
        ws.write_datetime(fila, 3, m['entrada'], f_hora)
        if m['salida'] is None:
            ws.write(fila, 4, 'sin salida', f_centro)
            ws.write(fila, 5, '', f_celda)
        else:
            otro_dia = m['salida'].date() != m['entrada'].date()
            ws.write_datetime(fila, 4, m['salida'], f_hora_otro if otro_dia else f_hora)
            ws.write_number(fila, 5, _hora_excel(m['horas']), f_horas)
        fila += 1
    ws.freeze_panes(1, 1)
    ws.repeat_rows(0)
    if d['marcas']:
        ws.autofilter(0, 0, fila - 1, len(cols) - 1)
    ws.write(fila + 1, 0, 'Horas en la zona horaria %s.' % d['zona'], f_nota)

    wb.close()
    return salida.getvalue()
