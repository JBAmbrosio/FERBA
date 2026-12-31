# -*- coding: utf-8 -*-
"""Revision de asistencia: la pantalla de inicio de RH.

Junta lo que RH tiene que arreglar antes del corte de la contadora, y nada mas:

- Sin salida: una entrada de un dia anterior que nunca se cerro.
- Al reves: el checador es un INTERRUPTOR. Si alguien olvida checar la salida, su
  siguiente marca cierra la entrada vieja y desde ahi todo queda invertido
  (entra en la tarde, sale a la manana siguiente) hasta que marca dos veces.
  Esas marcas se agrupan en una "cadena" y se acomodan de una vez: se toman las
  marcas reales y se emparejan por dia.
- Mas de 14 h en el mismo dia.
- No checo: dia laborable sin ninguna marca de alguien que SI checa.
- ¿Debe checar?: quien no ha checado en 30 dias sale UNA vez, no una falta por dia.

Y el corte de la semana: horas por persona y dia, aprobar (cierra el periodo con
candado) e imprimir. Todo cambio deja constancia en la ficha del empleado.
"""

import base64
import logging
from datetime import datetime, time, timedelta

import pytz
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .corte_excel import construir_xlsx
from .ferba_asistencia_dia import MIN_ANTES, inicio_horario
from .hr_attendance import dia_operacion, hora_corte, tz_operacion

_logger = logging.getLogger(__name__)

GRUPO = 'ferba_asistencia.group_ferba_asistencia'
# Dos marcas a menos de esto son la misma (doble toque o la marca con la que se
# "resincroniza" el interruptor). Corto a proposito: una comida dura mas.
MIN_DOBLE = 5
UMBRAL_LARGA = 14.0
DIAS_SIN_CHECAR = 30
DIAS = ['lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom']
DIAS_LARGO = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo']
MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']
MESES_LARGO = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
               'septiembre', 'octubre', 'noviembre', 'diciembre']
# La semana de nomina de FERBA va de miercoles a martes (Jennifer, RH, 16-dic-2026).
# 0 = lunes ... 6 = domingo; se cambia con el parametro ferba_asistencia.inicio_semana.
INICIO_SEMANA_DEFAULT = 2


def inicio_semana(env):
    """Dia en que arranca la semana del corte (0 = lunes ... 6 = domingo)."""
    valor = env['ir.config_parameter'].sudo().get_param('ferba_asistencia.inicio_semana')
    try:
        return int(valor) % 7 if valor not in (None, False, '') else INICIO_SEMANA_DEFAULT
    except (TypeError, ValueError):
        return INICIO_SEMANA_DEFAULT


def _hhmm(dt_local):
    return dt_local.strftime('%H:%M')


def _hhmm_float(h):
    minutos = int(round((h or 0.0) * 60))
    return '%02d:%02d' % (minutos // 60, minutos % 60)


def _dia_txt(d):
    return '%s %d %s' % (DIAS[d.weekday()], d.day, MESES[d.month - 1])


def _horas_txt(h):
    minutos = int(round((h or 0.0) * 60))
    return '%d:%02d' % (minutos // 60, minutos % 60)


class FerbaAsistenciaRevision(models.AbstractModel):
    _name = 'ferba.asistencia.revision'
    _description = 'Revision de asistencia (pantalla de RH)'

    # ------------------------------------------------------------------
    # Utilidades
    # ------------------------------------------------------------------
    def _exigir_grupo(self):
        if not self.env.user.has_group(GRUPO):
            raise AccessError('Necesitas el permiso "FERBA / Control de Asistencia".')

    @api.model
    def _tz(self, emp=None):
        # Las horas se ven en la zona que tiene configurada en su usuario quien
        # revisa (Jennifer: America/Mazatlan). La de la ficha de cada empleado NO
        # sirve (11 tienen "UTC", ver tz_operacion); sin zona en el usuario, la de
        # operacion.
        nombre = self.env.user.tz
        if nombre:
            try:
                return pytz.timezone(nombre)
            except pytz.UnknownTimeZoneError:
                pass
        return tz_operacion(self.env)

    @api.model
    def _hoy(self, tz=None):
        return datetime.now(tz or self._tz()).date()

    @api.model
    def _ini_semana(self, fecha):
        """Primer dia de la semana del corte que contiene `fecha`."""
        fecha = fields.Date.to_date(fecha)
        return fecha - timedelta(days=(fecha.weekday() - inicio_semana(self.env)) % 7)

    @staticmethod
    def _loc(dt, tz):
        return pytz.UTC.localize(dt).astimezone(tz)

    @staticmethod
    def _a_utc(fecha, hhmm, tz):
        try:
            h, m = [int(x) for x in str(hhmm).split(':')[:2]]
            local = datetime.combine(fecha, time(h, m))
        except (TypeError, ValueError):
            raise UserError('La hora "%s" no es valida.' % hhmm)
        return tz.localize(local).astimezone(pytz.UTC).replace(tzinfo=None)

    @api.model
    def _horario(self, emp, fecha):
        """(entrada, salida) del horario del empleado ese dia, como 'HH:MM'."""
        cal = emp.resource_calendar_id
        lineas = cal.attendance_ids.filtered(
            lambda l: not getattr(l, 'display_type', False)
            and int(l.dayofweek) == fecha.weekday()) if cal else []
        if not lineas:
            return '08:00', '17:30'
        return (_hhmm_float(min(lineas.mapped('hour_from'))),
                _hhmm_float(max(lineas.mapped('hour_to'))))

    @api.model
    def _txt_marca(self, att, tz):
        ent = self._loc(att.check_in, tz)
        if not att.check_out or att.ferba_salida_olvidada:
            return '%s %s → sin salida' % (_dia_txt(ent.date()), _hhmm(ent))
        sal = self._loc(att.check_out, tz)
        if sal.date() == ent.date():
            return '%s %s → %s (%s h)' % (_dia_txt(ent.date()), _hhmm(ent), _hhmm(sal),
                                          _horas_txt(att.worked_hours))
        return '%s %s → %s %s (%s h)' % (_dia_txt(ent.date()), _hhmm(ent), _dia_txt(sal.date()),
                                         _hhmm(sal), _horas_txt(att.worked_hours))

    @api.model
    def _bitacora(self, emp, titulo, antes=None, despues=None):
        """Deja constancia en la ficha del empleado. Nunca tumba la correccion."""
        cuerpo = Markup('<b>%s</b>') % titulo
        if antes:
            cuerpo += Markup('<br/>Antes: %s') % '; '.join(antes)
        if despues:
            cuerpo += Markup('<br/>Queda: %s') % '; '.join(despues)
        try:
            with self.env.cr.savepoint():
                emp.message_post(body=cuerpo)
        except Exception:  # pragma: no cover - la bitacora no debe frenar a RH
            _logger.warning('No se pudo dejar la bitacora en %s', emp.display_name, exc_info=True)

    @api.model
    def _checadores(self):
        """(los que checan, los dudosos). Checa quien controla asistencia y, o
        marco en los ultimos 30 dias, o RH confirmo que debe checar."""
        emps = self.env['hr.employee'].search([('ferba_controla_asistencia', '=', True)])
        desde = fields.Datetime.now() - timedelta(days=DIAS_SIN_CHECAR)
        grupos = self.env['hr.attendance']._read_group(
            [('employee_id', 'in', emps.ids), ('check_in', '>=', desde)],
            groupby=['employee_id'], aggregates=['__count'])
        con_marca = {emp.id for emp, _n in grupos}
        checan = emps.filtered(lambda e: e.id in con_marca or e.ferba_checa_confirmado)
        return checan, emps - checan

    @api.model
    def _desde(self, hoy):
        """Desde cuando se revisa: el dia siguiente a la ultima semana aprobada;
        si no hay ninguna, el inicio de la semana pasada (lo de antes ya se cerro con
        el Excel). Una semana que se REABRE vuelve a entrar. Nunca mas de 45 dias atras."""
        tope = self._ini_semana(hoy - timedelta(days=45))
        Periodo = self.env['ferba.periodo']
        cerrado = Periodo.search([('estado', '=', 'cerrado')], order='fecha_fin desc', limit=1)
        desde = cerrado.fecha_fin + timedelta(days=1) if cerrado \
            else self._ini_semana(hoy) - timedelta(days=7)
        reabiertas = Periodo.search([('estado', '=', 'abierto'), ('fecha_inicio', '<', desde),
                                     ('fecha_inicio', '>=', tope)]).filtered(
            lambda p: p.fecha_inicio == self._ini_semana(p.fecha_inicio)
            and p.fecha_fin == p.fecha_inicio + timedelta(days=6))
        if reabiertas:
            desde = min(reabiertas.mapped('fecha_inicio'))
        return max(desde, tope)

    # ------------------------------------------------------------------
    # Los casos
    # ------------------------------------------------------------------
    @api.model
    def _cruza(self, att, tz):
        # Por dia del checador (arranca a las 4): una salida a las 00:30 no es "al reves".
        return bool(att.check_out) and not att.ferba_salida_olvidada and \
            dia_operacion(self.env, att.check_in, tz) != dia_operacion(self.env, att.check_out, tz)

    @api.model
    def _cadenas(self, desde, hasta):
        """Marcas que pasan de un dia a otro, agrupadas en cadenas: marcas
        seguidas del mismo empleado sin una marca normal en medio."""
        Att = self.env['hr.attendance']
        tz0 = self._tz()
        ini = self._a_utc(desde, '00:00', tz0) - timedelta(days=2)
        fin = self._a_utc(hasta + timedelta(days=1), '00:00', tz0) + timedelta(days=1)
        cands = Att.search([('check_out', '!=', False), ('validada', '=', False),
                            ('employee_id.ferba_controla_asistencia', '=', True),
                            ('check_in', '>=', ini), ('check_in', '<', fin)],
                           order='employee_id, check_in')
        por_emp = {}
        for a in cands:
            tz = self._tz(a.employee_id)
            if self._cruza(a, tz):
                fecha_in = self._loc(a.check_in, tz).date()
                fecha_out = self._loc(a.check_out, tz).date()
                if fecha_out >= desde and fecha_in <= hasta:
                    por_emp[a.employee_id] = por_emp.get(a.employee_id, Att) | a
        cadenas = []
        for emp, cruzadas in por_emp.items():
            linea = Att.search([
                ('employee_id', '=', emp.id),
                ('check_in', '>=', min(cruzadas.mapped('check_in')) - timedelta(days=1)),
                ('check_in', '<=', max(cruzadas.mapped('check_in')) + timedelta(days=1)),
            ], order='check_in')
            actual = Att
            for a in linea:
                if a in cruzadas:
                    actual |= a
                elif actual:
                    cadenas.append((emp, actual))
                    actual = Att
            if actual:
                cadenas.append((emp, actual))
        return cadenas

    @api.model
    def _casos(self, desde, hasta, todas_abiertas=False):
        """Los casos por revisar entre `desde` y `hasta` (fechas locales)."""
        Att = self.env['hr.attendance']
        Dia = self.env['ferba.asistencia.dia']
        hoy = self._hoy()
        casos = {'sin_salida': [], 'cadenas': [], 'largas': [], 'no_checo': [], 'quien': []}

        # Quien NO usa el checador (Configuracion) no sale en ningun caso, aunque
        # alguna vez cheque: antes solo se filtraba en "no checo" y "¿debe checar?",
        # y una marca suelta suya volvia a sacarlo aqui.
        # 1) Sin salida: entrada de un dia anterior que nunca se cerro, o que el
        #    checador cerro como "salida olvidada" al registrar su siguiente marca.
        for a in Att.search(['|', ('check_out', '=', False), ('ferba_salida_olvidada', '=', True),
                             ('employee_id.ferba_controla_asistencia', '=', True)],
                            order='check_in'):
            tz = self._tz(a.employee_id)
            ent = self._loc(a.check_in, tz)
            if ent.date() >= self._hoy(tz):
                continue  # esta trabajando ahora: no es un error
            if not todas_abiertas and not (desde <= ent.date() <= hasta):
                continue
            h_ini, h_fin = self._horario(a.employee_id, ent.date())
            casos['sin_salida'].append({
                'id': a.id, 'clave': 's%d' % a.id,
                'empleado': a.employee_id.name, 'emp_id': a.employee_id.id,
                'fecha': str(ent.date()), 'dia_txt': _dia_txt(ent.date()),
                'anio': ent.year if ent.year != hoy.year else False,
                'entrada': _hhmm(ent), 'entrada_sug': h_ini, 'salida_sug': h_fin,
                # Una "entrada" de la tarde casi siempre fue su salida (no checo al llegar).
                'tarde': ent.hour >= 12,
                'olvidada': bool(a.ferba_salida_olvidada),
            })

        # 2) Al reves: cadenas de marcas que pasan de un dia a otro.
        for emp, cad in self._cadenas(desde, hasta):
            tz = self._tz(emp)
            primera = self._loc(cad[0].check_in, tz).date()
            ultima = self._loc(cad[-1].check_out, tz).date()
            casos['cadenas'].append({
                'clave': 'c%d' % cad[0].id, 'att_ids': cad.ids,
                'empleado': emp.name, 'emp_id': emp.id,
                'desde_txt': _dia_txt(primera), 'hasta_txt': _dia_txt(ultima),
                'n': len(cad),
                'muestra': [self._txt_marca(a, tz) for a in cad[:3]],
                'mas': max(0, len(cad) - 3),
            })

        # 3) Mas de 14 h en el mismo dia.
        tz0 = self._tz()
        largas = Att.search([
            ('check_out', '!=', False), ('validada', '=', False),
            ('employee_id.ferba_controla_asistencia', '=', True),
            ('worked_hours', '>=', UMBRAL_LARGA),
            ('check_in', '>=', self._a_utc(desde, '00:00', tz0) - timedelta(days=1)),
            ('check_in', '<', self._a_utc(hasta + timedelta(days=1), '00:00', tz0) + timedelta(days=1)),
        ], order='check_in')
        for a in largas:
            tz = self._tz(a.employee_id)
            ent, sal = self._loc(a.check_in, tz), self._loc(a.check_out, tz)
            if self._cruza(a, tz) or not (desde <= ent.date() <= hasta):
                continue
            casos['largas'].append({
                'id': a.id, 'clave': 'l%d' % a.id,
                'empleado': a.employee_id.name, 'emp_id': a.employee_id.id,
                'fecha': str(ent.date()), 'dia_txt': _dia_txt(ent.date()),
                'entrada': _hhmm(ent), 'salida': _hhmm(sal), 'horas': _horas_txt(a.worked_hours),
            })

        # 4) No checo: dia laborable sin marca de alguien que si checa.
        # Un dia dentro de una cadena al reves NO se pregunta aqui: su marca esta en
        # la cadena (ej. la entrada de las 06:43 quedo como "salida" del dia anterior)
        # y al acomodarla el dia recibe sus horas. Preguntarlo antes invitaria a poner
        # una falta que no lo es; si tras acomodar sigue sin marca, aparece entonces.
        en_cadena = set()
        for c in casos['cadenas']:
            en_cadena |= self._dias_cadena(c)
        checan, dudosos = self._checadores()
        ayer = min(hasta, hoy - timedelta(days=1))
        if checan and desde <= ayer:
            Dia.generar_periodo(desde, ayer, checan.ids)
            for d in Dia.search([('employee_id', 'in', checan.ids),
                                 ('fecha', '>=', desde), ('fecha', '<=', ayer),
                                 ('estado', '=', 'ausente'), ('revision', '=', False)],
                                order='fecha desc, employee_id'):
                if (d.employee_id.id, str(d.fecha)) in en_cadena:
                    continue
                h_ini, h_fin = self._horario(d.employee_id, d.fecha)
                casos['no_checo'].append({
                    'id': d.id, 'clave': 'n%d' % d.id,
                    'empleado': d.employee_id.name, 'emp_id': d.employee_id.id,
                    'fecha': str(d.fecha), 'dia_txt': _dia_txt(d.fecha),
                    'entrada_sug': h_ini, 'salida_sug': h_fin,
                })

        # 5) ¿Debe checar? Una sola vez por persona.
        for e in dudosos.sorted('name'):
            casos['quien'].append({
                'id': e.id, 'clave': 'q%d' % e.id, 'empleado': e.name,
                'puesto': e.job_title or e.job_id.name or '',
                'depto': e.department_id.name or '',
            })
        return casos

    @api.model
    def _dias_cadena(self, c):
        """(empleado, fecha) de una cadena: del dia de su primera entrada al de su
        ultima salida, con los dias de en medio."""
        tz = self._tz()
        cad = self.env['hr.attendance'].browse(c['att_ids'])
        d = min(self._loc(a.check_in, tz).date() for a in cad)
        fin = max(self._loc(a.check_out or a.check_in, tz).date() for a in cad)
        dias = set()
        while d <= fin:
            dias.add((c['emp_id'], str(d)))
            d += timedelta(days=1)
        return dias

    @api.model
    def _dias_con_caso(self, casos):
        """(empleado, fecha) que tienen algo pendiente, para pintar el corte."""
        marcas = set()
        for c in casos['sin_salida'] + casos['largas'] + casos['no_checo']:
            marcas.add((c['emp_id'], c['fecha']))
        for c in casos['cadenas']:
            marcas |= self._dias_cadena(c)
        return marcas

    # ------------------------------------------------------------------
    # Lo que pide la pantalla
    # ------------------------------------------------------------------
    @api.model
    def revision_datos(self):
        self._exigir_grupo()
        hoy = self._hoy()
        desde = self._desde(hoy)
        casos = self._casos(desde, hoy - timedelta(days=1), todas_abiertas=True)
        total = sum(len(v) for v in casos.values())
        tz = self._tz()
        return dict(casos, total=total, desde_txt=_dia_txt(desde),
                    hoy_txt=_dia_txt(hoy), hora_txt=_hhmm(datetime.now(tz)),
                    zona=tz.zone.split('/')[-1].replace('_', ' '),
                    zona_usuario=bool(self.env.user.tz))

    @api.model
    def _semana_por_defecto(self, hoy):
        ini_actual = self._ini_semana(hoy)
        ini_pasada = ini_actual - timedelta(days=7)
        aprobada = self.env['ferba.periodo'].search_count([
            ('estado', '=', 'cerrado'), ('fecha_inicio', '=', ini_pasada),
            ('fecha_fin', '=', ini_pasada + timedelta(days=6))])
        return ini_actual if aprobada else ini_pasada

    @api.model
    def _titulo_semana(self, ini, fin):
        if ini.month == fin.month:
            return 'Semana del %d al %d de %s' % (ini.day, fin.day, MESES_LARGO[fin.month - 1])
        return 'Semana del %d de %s al %d de %s' % (
            ini.day, MESES_LARGO[ini.month - 1], fin.day, MESES_LARGO[fin.month - 1])

    @api.model
    def revision_semana(self, inicio=False):
        """El corte de una semana (de miercoles a martes, ver inicio_semana):
        horas por persona y dia."""
        self._exigir_grupo()
        Dia = self.env['ferba.asistencia.dia']
        hoy = self._hoy()
        ini = self._ini_semana(inicio) if inicio else self._semana_por_defecto(hoy)
        fin = ini + timedelta(days=6)
        checan, dudosos = self._checadores()
        periodo = self.env['ferba.periodo'].search([
            ('fecha_inicio', '=', ini), ('fecha_fin', '=', fin)], limit=1)
        aprobada = bool(periodo and periodo.estado == 'cerrado')
        # Antes de donde empieza la revision (lo que ya se cerro con el Excel):
        # solo consulta, sin casos pendientes ni boton de aprobar.
        consulta = not aprobada and fin < self._desde(hoy)
        hasta = min(fin, hoy)
        if ini <= hasta and checan:
            Dia.generar_periodo(ini, hasta, checan.ids)
        if consulta:
            casos = {'sin_salida': [], 'cadenas': [], 'largas': [], 'no_checo': [], 'quien': []}
        else:
            casos = self._casos(ini, fin)
        pendientes = sum(len(casos[k]) for k in ('sin_salida', 'cadenas', 'largas', 'no_checo'))
        con_caso = self._dias_con_caso(casos)
        filas_dia = Dia.search([('employee_id', 'in', checan.ids),
                                ('fecha', '>=', ini), ('fecha', '<=', fin)])
        por_clave = {(r.employee_id.id, r.fecha): r for r in filas_dia}
        # El domingo solo sale si alguien trabajo ese dia (con la semana de
        # miercoles a martes queda a media tabla).
        hay_domingo = any(r.fecha.weekday() == 6 and r.horas_trabajadas for r in filas_dia)
        fechas = [ini + timedelta(days=i) for i in range(7)]
        fechas = [d for d in fechas if d.weekday() != 6 or hay_domingo]

        filas = []
        hay_antes = False
        for emp in checan.sorted('name'):
            celdas, total, faltas, antes_pend = [], 0.0, 0, 0.0
            for d in fechas:
                r = por_clave.get((emp.id, d))
                if d > hoy or not r:
                    celdas.append({'txt': '', 'cls': 'fut'})
                    continue
                horas = r.horas_trabajadas or 0.0
                if d == hoy and (r.abierta or not horas):
                    # Hoy todavia no termina: ni falta ni horas finales.
                    celdas.append({'txt': 'hoy' if r.abierta else '', 'cls': 'off'})
                    continue
                if (emp.id, str(d)) in con_caso:
                    celdas.append({'txt': '!', 'cls': 'pend'})
                elif r.estado == 'ausente' and r.revision == 'falta':
                    celdas.append({'txt': 'F', 'cls': 'falta', 'dia_id': r.id,
                                   'title': 'Falta (clic para quitarla)'})
                    faltas += 1
                elif r.estado == 'ausente' and r.revision == 'justificada':
                    celdas.append({'txt': 'J', 'cls': 'just', 'dia_id': r.id,
                                   'title': '%s (clic para quitarla)' % (r.revision_nota or 'Justificada')})
                elif r.estado == 'permiso':
                    celdas.append({'txt': 'P', 'cls': 'just'})
                elif r.estado == 'sin_goce':
                    celdas.append({'txt': 'SG', 'cls': 'singoce',
                                   'title': 'Permiso sin goce de sueldo (no se paga)'})
                elif r.estado in ('descanso', 'festivo') and not horas:
                    celdas.append({'txt': '·', 'cls': 'off'})
                elif r.estado == 'ausente':
                    # Solo en modo consulta: un dia sin marca que nadie reviso.
                    celdas.append({'txt': '–', 'cls': 'aus', 'title': 'No checó'})
                else:
                    celda = {'txt': _horas_txt(horas), 'h': horas,
                             'cls': 'corta' if r.estado == 'corta' else 'ok'}
                    antes = self._antes_celda(r)
                    if antes:
                        celda['antes'] = antes
                        celda['title'] = antes['title']
                        antes_pend += antes['pend_h']
                        hay_antes = True
                    celdas.append(celda)
                    total += horas
            filas.append({'emp_id': emp.id, 'empleado': emp.name, 'celdas': celdas,
                          'total': _horas_txt(total), 'total_h': total, 'faltas': faltas,
                          'antes_pend': _horas_txt(antes_pend) if antes_pend >= MIN_ANTES else ''})

        return {
            'inicio': str(ini),
            'lunes': str(ini),  # nombre viejo: una pestaña abierta antes de actualizar lo pide
            'anterior': str(ini - timedelta(days=7)),
            'siguiente': str(ini + timedelta(days=7)),
            'hay_siguiente': ini + timedelta(days=7) <= hoy,
            'titulo': self._titulo_semana(ini, fin),
            'dias': [_dia_txt(d).rsplit(' ', 1)[0] for d in fechas],
            'filas': filas,
            'hay_antes': hay_antes,
            'pendientes': pendientes,
            'dudosos': len(dudosos),
            'terminada': fin < hoy,
            'consulta': consulta,
            'aprobada': aprobada,
            'aprobada_por': periodo.cerrado_por.name if aprobada else False,
        }

    # ------------------------------------------------------------------
    # Correcciones (cada una deja constancia en la ficha del empleado)
    # ------------------------------------------------------------------
    @api.model
    def revision_cerrar_marca(self, att_id, entrada, salida):
        """Pone entrada/salida a una marca (sin salida o de mas de 14 h)."""
        self._exigir_grupo()
        att = self.env['hr.attendance'].browse(int(att_id)).exists()
        if not att:
            raise UserError('Esa marca ya no existe. Actualiza la pantalla.')
        emp = att.employee_id
        tz = self._tz(emp)
        orig_in = self._loc(att.check_in, tz)
        fecha = orig_in.date()
        ent = self._a_utc(fecha, entrada, tz)
        sal = self._a_utc(fecha, salida, tz)
        vals = {'check_out': sal, 'out_mode': 'manual'}
        if salida == _hhmm(orig_in):
            # "Esa marca fue su salida": la marca real pasa a ser la salida, exacta.
            vals = {'check_out': att.check_in, 'out_mode': att.in_mode or 'manual'}
            sal = att.check_in
        elif att.check_out and salida == _hhmm(self._loc(att.check_out, tz)):
            vals = {}
            sal = att.check_out
        if entrada != _hhmm(orig_in):
            vals.update({'check_in': ent, 'in_mode': 'manual'})
        else:
            ent = att.check_in
        if sal <= ent:
            raise UserError('La salida tiene que ser despues de la entrada.')
        if sal > fields.Datetime.now():
            raise UserError('La salida no puede ser una hora que todavia no pasa.')
        antes = [self._txt_marca(att, tz)]
        if not vals:
            return True
        att.write(vals)
        self._bitacora(emp, 'Asistencia corregida por %s (%s)' % (self.env.user.name, _dia_txt(fecha)),
                       antes, [self._txt_marca(att, tz)])
        self.env['ferba.asistencia.dia'].generar_periodo(fecha, fecha, [emp.id])
        return True

    @api.model
    def revision_esta_bien(self, att_ids):
        """RH confirma que estas marcas estan bien (no son error)."""
        self._exigir_grupo()
        atts = self.env['hr.attendance'].browse([int(i) for i in att_ids]).exists()
        if not atts:
            return True
        atts.write({'validada': True, 'validada_por': self.env.user.id,
                    'validada_el': fields.Datetime.now()})
        for emp in atts.employee_id:
            tz = self._tz(emp)
            self._bitacora(emp, 'Asistencia confirmada como correcta por %s' % self.env.user.name,
                           [self._txt_marca(a, tz) for a in atts.filtered(lambda x: x.employee_id == emp)])
        return True

    @api.model
    def _juego_cadena(self, att_ids):
        """La cadena y las marcas del mismo empleado en esos dias (se reacomodan juntas)."""
        Att = self.env['hr.attendance']
        cad = Att.browse([int(i) for i in att_ids]).exists()
        if not cad:
            raise UserError('Esas marcas ya no existen. Actualiza la pantalla.')
        if len(cad.employee_id) != 1:
            raise UserError('Una cadena es de un solo empleado.')
        emp = cad.employee_id
        tz = self._tz(emp)
        puntos = [a.check_in for a in cad] + [a.check_out for a in cad if a.check_out]
        d0 = self._loc(min(puntos), tz).date()
        d1 = self._loc(max(puntos), tz).date()
        ini = self._a_utc(d0, '00:00', tz)
        fin = self._a_utc(d1 + timedelta(days=1), '00:00', tz)
        vecinos = Att.search([
            ('employee_id', '=', emp.id), ('id', 'not in', cad.ids),
            '|', '&', ('check_in', '>=', ini), ('check_in', '<', fin),
            '&', ('check_out', '>=', ini), ('check_out', '<', fin)])
        return emp, tz, (cad | vecinos).sorted('check_in')

    @api.model
    def _propuesta(self, emp, tz, juego):
        """Empareja las marcas reales por dia: la primera es la entrada y la
        ultima la salida (o en pares, si son 4). Lo que falte lo pone RH."""
        marcas = []
        for a in juego:
            marcas.append((a.check_in, a.in_mode or 'manual'))
            if a.check_out:
                marcas.append((a.check_out, a.out_mode or 'manual'))
        marcas.sort(key=lambda m: m[0])
        limpias = []
        for m in marcas:
            if limpias and m[0] - limpias[-1][0] <= timedelta(minutes=MIN_DOBLE):
                continue
            limpias.append(m)
        por_dia = {}
        for dt, _modo in limpias:
            por_dia.setdefault(self._loc(dt, tz).date(), []).append(self._loc(dt, tz))
        hoy = self._hoy(tz)
        dias = []
        for d in sorted(por_dia):
            ms = por_dia[d]
            h_ini, h_fin = self._horario(emp, d)
            pares, ignoradas = [], []
            if len(ms) == 1:
                hh = _hhmm(ms[0])
                mitad = _hhmm_float((int(h_ini[:2]) + int(h_ini[3:]) / 60.0
                                     + int(h_fin[:2]) + int(h_fin[3:]) / 60.0) / 2)
                if d == hoy:
                    pares.append({'entrada': hh, 'salida': '', 'abierta': True})
                elif hh < mitad:
                    pares.append({'entrada': hh, 'salida': h_fin, 'falta_salida': True})
                else:
                    pares.append({'entrada': h_ini, 'salida': hh, 'falta_entrada': True})
            elif len(ms) % 2 == 0:
                for i in range(0, len(ms), 2):
                    pares.append({'entrada': _hhmm(ms[i]), 'salida': _hhmm(ms[i + 1])})
            else:
                pares.append({'entrada': _hhmm(ms[0]), 'salida': _hhmm(ms[-1])})
                ignoradas = [_hhmm(m) for m in ms[1:-1]]
            dias.append({'fecha': str(d), 'dia_txt': _dia_txt(d), 'pares': pares,
                         'ignoradas': ignoradas, 'hoy': d == hoy})
        originales = {}
        for dt, modo in limpias:
            loc = self._loc(dt, tz)
            originales[(str(loc.date()), _hhmm(loc))] = (dt, modo)
        return dias, originales

    @api.model
    def revision_propuesta_cadena(self, att_ids):
        self._exigir_grupo()
        emp, tz, juego = self._juego_cadena(att_ids)
        dias, _orig = self._propuesta(emp, tz, juego)
        return {'empleado': emp.name, 'att_ids': [int(i) for i in att_ids], 'juego_ids': juego.ids,
                'antes': [self._txt_marca(a, tz) for a in juego], 'dias': dias}

    @api.model
    def revision_aplicar_cadena(self, att_ids, juego_ids, dias):
        """Sustituye las marcas de la cadena por las de la propuesta (con las
        horas que RH haya ajustado). Las horas que no se tocaron conservan su
        segundo exacto y su origen (checador, computadora)."""
        self._exigir_grupo()
        Att = self.env['hr.attendance']
        emp, tz, juego = self._juego_cadena(att_ids)
        if set(juego.ids) != {int(i) for i in juego_ids}:
            raise UserError('Las marcas de %s cambiaron mientras revisabas. Vuelve a abrir '
                            '"Acomodar".' % emp.name)
        _dias, originales = self._propuesta(emp, tz, juego)
        hoy = self._hoy(tz)
        ahora = fields.Datetime.now()
        nuevos = []
        for d in dias or []:
            fecha = fields.Date.to_date(d.get('fecha'))
            for p in d.get('pares') or []:
                ent, sal = (p.get('entrada') or '').strip(), (p.get('salida') or '').strip()
                if not ent:
                    raise UserError('Falta la hora de entrada del %s.' % _dia_txt(fecha))
                if not sal and fecha != hoy:
                    raise UserError('Falta la hora de salida del %s.' % _dia_txt(fecha))
                ent_dt, ent_modo = originales.get((str(fecha), ent)) or (self._a_utc(fecha, ent, tz), 'manual')
                vals = {'employee_id': emp.id, 'check_in': ent_dt, 'in_mode': ent_modo}
                if sal:
                    sal_dt, sal_modo = originales.get((str(fecha), sal)) or (self._a_utc(fecha, sal, tz), 'manual')
                    if sal_dt <= ent_dt:
                        raise UserError('El %s la salida queda antes de la entrada.' % _dia_txt(fecha))
                    if sal_dt > ahora:
                        raise UserError('El %s la salida es una hora que todavia no pasa.' % _dia_txt(fecha))
                    vals.update({'check_out': sal_dt, 'out_mode': sal_modo})
                nuevos.append(vals)
        if not nuevos:
            raise UserError('No quedo ninguna marca.')
        nuevos.sort(key=lambda v: v['check_in'])
        for a, b in zip(nuevos, nuevos[1:]):
            if not a.get('check_out') or a['check_out'] > b['check_in']:
                raise UserError('Las horas se enciman (%s). Revisalas.'
                                % _dia_txt(self._loc(b['check_in'], tz).date()))
        antes = [self._txt_marca(a, tz) for a in juego]
        fechas = [self._loc(a.check_in, tz).date() for a in juego]
        with self.env.cr.savepoint():
            juego.unlink()
            creados = Att.create(nuevos)
        self._bitacora(emp, 'Marcas acomodadas por %s (el checador habia quedado al reves)'
                       % self.env.user.name, antes, [self._txt_marca(a, tz) for a in creados])
        fechas += [self._loc(a.check_in, tz).date() for a in creados]
        self.env['ferba.asistencia.dia'].generar_periodo(min(fechas), max(fechas), [emp.id])
        return True

    @api.model
    def revision_registrar_dia(self, dia_id, entrada, salida):
        """Registra entrada y salida de un dia en que no checo pero si trabajo."""
        self._exigir_grupo()
        dia = self.env['ferba.asistencia.dia'].browse(int(dia_id)).exists()
        if not dia:
            raise UserError('Ese dia ya no esta en la lista. Actualiza la pantalla.')
        emp = dia.employee_id
        tz = self._tz(emp)
        ent = self._a_utc(dia.fecha, entrada, tz)
        sal = self._a_utc(dia.fecha, salida, tz)
        if sal <= ent:
            raise UserError('La salida tiene que ser despues de la entrada.')
        att = self.env['hr.attendance'].create({
            'employee_id': emp.id, 'check_in': ent, 'check_out': sal,
            'in_mode': 'manual', 'out_mode': 'manual'})
        self._bitacora(emp, 'Horas registradas por %s (no checo)' % self.env.user.name,
                       None, [self._txt_marca(att, tz)])
        self.env['ferba.asistencia.dia'].generar_periodo(dia.fecha, dia.fecha, [emp.id])
        return True

    @api.model
    def revision_marcar_dia(self, dia_id, tipo, nota=''):
        """Falta o justificada para un dia sin marca."""
        self._exigir_grupo()
        if tipo not in ('falta', 'justificada'):
            raise UserError('Opcion no valida.')
        nota = (nota or '').strip()
        if tipo == 'justificada' and not nota:
            raise UserError('Escribe el motivo (permiso, vacaciones, trabajo fuera...).')
        dia = self.env['ferba.asistencia.dia'].browse(int(dia_id)).exists()
        if not dia:
            raise UserError('Ese dia ya no esta en la lista. Actualiza la pantalla.')
        dia.write({'revision': tipo, 'revision_nota': nota or False,
                   'revision_por': self.env.user.id, 'revision_el': fields.Datetime.now()})
        self._bitacora(dia.employee_id, '%s el %s (%s)%s' % (
            'Falta' if tipo == 'falta' else 'Dia justificado', _dia_txt(dia.fecha),
            self.env.user.name, (': ' + nota) if nota else ''))
        return True

    @api.model
    def revision_deshacer_dia(self, dia_id):
        """Quita la falta / justificacion de un dia (vuelve a "por revisar")."""
        self._exigir_grupo()
        dia = self.env['ferba.asistencia.dia'].browse(int(dia_id)).exists()
        if not dia or not dia.revision:
            return True
        antes = 'Falta' if dia.revision == 'falta' else 'Justificado'
        dia.write({'revision': False, 'revision_nota': False,
                   'revision_por': False, 'revision_el': False})
        self._bitacora(dia.employee_id, 'Se quito "%s" del %s (%s)' % (
            antes, _dia_txt(dia.fecha), self.env.user.name))
        return True

    @api.model
    def revision_quien_checa(self, emp_id, checa):
        """RH contesta una vez si esta persona debe checar."""
        self._exigir_grupo()
        emp = self.env['hr.employee'].browse(int(emp_id)).exists()
        if not emp:
            raise UserError('Empleado no encontrado.')
        if checa:
            emp.sudo().write({'ferba_checa_confirmado': True})
            self._bitacora(emp, 'Debe checar (lo confirmo %s)' % self.env.user.name)
        else:
            self.revision_no_usa_checador([emp.id], True)
        return True

    # ------------------------------------------------------------------
    # Llegar antes de su hora: no cuenta salvo que RH lo autorice
    # ------------------------------------------------------------------
    @api.model
    def _antes_celda(self, r):
        """Lo que la celda del corte dice de la llegada antes de su hora (o False)."""
        antes = r.horas_antes or 0.0
        if antes < MIN_ANTES:
            return False
        aut = min(r.antes_autorizado or 0.0, antes)
        pend = antes - aut
        if aut < MIN_ANTES:
            estado = 'pend'
            nota = 'Llegó %s antes de su hora: no cuenta.' % _horas_txt(antes)
        elif pend < MIN_ANTES:
            estado = 'todo'
            nota = 'Llegó %s antes de su hora: autorizado por RH, sí cuenta.' % _horas_txt(antes)
        else:
            estado = 'parte'
            nota = 'Llegó %s antes de su hora: RH autorizó %s.' % (_horas_txt(antes), _horas_txt(aut))
        if r.antes_nota and aut >= MIN_ANTES:
            nota += ' (%s)' % r.antes_nota
        return {'dia_id': r.id, 'txt': _horas_txt(antes), 'aut': _horas_txt(aut),
                'pend_h': pend if pend >= MIN_ANTES else 0.0, 'estado': estado, 'nota': nota,
                'title': nota + ' Clic para ver o cambiar.'}

    @api.model
    def _semana_bloqueada(self, dia):
        return bool(self.env['ferba.periodo'].periodos_que_cubren(dia.fecha, dia.employee_id.company_id))

    @api.model
    def revision_antes(self, dia_id):
        """Detalle de un dia en que llego antes de su hora, para autorizarlo."""
        self._exigir_grupo()
        Dia = self.env['ferba.asistencia.dia']
        dia = Dia.browse(int(dia_id)).exists()
        if not dia:
            raise UserError('Ese día ya no está. Actualiza la pantalla.')
        emp = dia.employee_id
        tz = self._tz()
        tzop = tz_operacion(self.env)
        ini = tzop.localize(datetime.combine(dia.fecha, time(0, 0))).astimezone(pytz.UTC).replace(tzinfo=None)
        marcas = self.env['hr.attendance'].search([
            ('employee_id', '=', emp.id), ('check_in', '>=', ini),
            ('check_in', '<', ini + timedelta(days=1))], order='check_in')
        h_ini = inicio_horario(emp.resource_calendar_id, dia.fecha)
        antes = dia.horas_antes or 0.0
        aut = min(dia.antes_autorizado or 0.0, antes)
        ini_sem = self._ini_semana(dia.fecha)
        semana = []
        for d in Dia.search([('employee_id', '=', emp.id), ('fecha', '>=', ini_sem),
                             ('fecha', '<=', ini_sem + timedelta(days=6)),
                             ('horas_antes', '>=', MIN_ANTES)], order='fecha'):
            c = self._antes_celda(d)
            if c:
                semana.append({'id': d.id, 'dia_txt': _dia_txt(d.fecha), 'antes': c['txt'],
                               'aut': c['aut'], 'estado': c['estado'], 'pend_h': c['pend_h'],
                               'este': d.id == dia.id})
        return {
            'dia_id': dia.id,
            'empleado': emp.name,
            'fecha_txt': '%s %d de %s' % (DIAS_LARGO[dia.fecha.weekday()], dia.fecha.day,
                                          MESES_LARGO[dia.fecha.month - 1]),
            'entrada': _hhmm(self._loc(marcas[0].check_in, tz)) if marcas else '',
            'inicio': _hhmm_float(h_ini) if h_ini is not None else '',
            'marcas': [self._txt_marca(a, tz) for a in marcas],
            'antes_h': antes, 'antes_txt': _horas_txt(antes),
            'aut_h': aut, 'aut_txt': _horas_txt(aut),
            'checadas_txt': _horas_txt(dia.horas_checadas),
            'cuentan_txt': _horas_txt(dia.horas_trabajadas),
            'nota': dia.antes_nota or '',
            'por': dia.antes_por.name if aut >= MIN_ANTES and dia.antes_por else '',
            'el': self._loc(dia.antes_el, tz).strftime('%d/%m/%Y %H:%M')
            if aut >= MIN_ANTES and dia.antes_el else '',
            'bloqueada': self._semana_bloqueada(dia),
            'semana': semana,
            'semana_pend_ids': [s['id'] for s in semana if s['pend_h'] >= MIN_ANTES],
            'semana_pend_txt': _horas_txt(sum(s['pend_h'] for s in semana)),
        }

    @api.model
    def revision_antes_autorizar(self, dia_ids, horas=False, nota=''):
        """RH decide cuanto de lo que llego antes de su hora cuenta.

        `horas` = False: todo lo que llego antes (de cada dia); un numero: esas
        horas (solo para UN dia; 0 = no cuenta nada). La marca no se toca."""
        self._exigir_grupo()
        Dia = self.env['ferba.asistencia.dia']
        dias = Dia.browse([int(i) for i in dia_ids or []]).exists()
        if not dias:
            raise UserError('Esos días ya no están. Actualiza la pantalla.')
        todo = horas is False or horas is None
        if not todo and len(dias) != 1:
            raise UserError('Una cantidad de horas se pone día por día.')
        nota = (nota or '').strip()
        for d in dias:
            if self._semana_bloqueada(d):
                raise UserError('La semana del %s ya está aprobada: reábrela para cambiarlo.'
                                % _dia_txt(d.fecha))
        ahora = fields.Datetime.now()
        por_emp = {}
        for d in dias.sorted('fecha'):
            antes = d.horas_antes or 0.0
            if antes < MIN_ANTES:
                continue
            if todo:
                nuevo = antes
            else:
                try:
                    nuevo = float(horas)
                except (TypeError, ValueError):
                    raise UserError('Escribe las horas como 1:10.')
                if nuevo < 0:
                    raise UserError('Las horas no pueden ser negativas.')
                if nuevo > antes + 1.0 / 120:
                    raise UserError('Llegó %s antes de su hora: no se puede autorizar más que eso.'
                                    % _horas_txt(antes))
                nuevo = min(nuevo, antes)
            if nuevo < MIN_ANTES:
                nuevo = 0.0
            previo = min(d.antes_autorizado or 0.0, antes)
            if abs(previo - nuevo) < 0.001 and (nota or '') == (d.antes_nota or ''):
                continue
            d.write({'antes_autorizado': nuevo,
                     'antes_nota': (nota or False) if nuevo else False,
                     'antes_por': self.env.user.id if nuevo else False,
                     'antes_el': ahora if nuevo else False})
            emp = d.employee_id
            lineas, fechas = por_emp.setdefault(emp, ([], []))
            lineas.append('%s: llegó %s antes, %s' % (
                _dia_txt(d.fecha), _horas_txt(antes),
                'no cuenta' if not nuevo else
                'cuenta todo' if nuevo >= antes - 0.001 else 'cuentan %s' % _horas_txt(nuevo)))
            fechas.append(d.fecha)
        for emp, (lineas, fechas) in por_emp.items():
            titulo = 'Llegada antes de su hora revisada por %s' % self.env.user.name
            if nota:
                titulo += ' (%s)' % nota
            self._bitacora(emp, titulo, None, lineas)
            Dia.generar_periodo(min(fechas), max(fechas), [emp.id])
        return True

    # ------------------------------------------------------------------
    # Configuracion: quien no usa el checador
    # ------------------------------------------------------------------
    @api.model
    def revision_config(self):
        """Empleados activos partidos en los que usan el checador y los que no,
        con cuantas veces checaron en los ultimos 30 dias (para decidir)."""
        self._exigir_grupo()
        todos = self.env['hr.employee'].search([], order='name')
        desde = fields.Datetime.now() - timedelta(days=DIAS_SIN_CHECAR)
        grupos = self.env['hr.attendance']._read_group(
            [('employee_id', 'in', todos.ids), ('check_in', '>=', desde)],
            groupby=['employee_id'], aggregates=['__count'])
        marcas = {emp.id: n for emp, n in grupos}

        def fila(e):
            return {'id': e.id, 'nombre': e.name, 'marcas': marcas.get(e.id, 0),
                    'puesto': e.job_title or e.job_id.name or '',
                    'depto': e.department_id.name or ''}

        ini = inicio_semana(self.env)
        return {'no_checan': [fila(e) for e in todos if not e.ferba_controla_asistencia],
                'checan': [fila(e) for e in todos if e.ferba_controla_asistencia],
                'zona_txt': self._tz().zone, 'hora_corte': hora_corte(self.env),
                'semana_txt': '%s a %s' % (DIAS_LARGO[ini], DIAS_LARGO[(ini + 6) % 7])}

    @api.model
    def revision_no_usa_checador(self, emp_ids, no_usa=True):
        """Mete o saca personas de "No usan el checador". Quien no lo usa no sale
        en la revision ni en el corte; quien vuelve queda confirmado como que debe
        checar (no se le vuelve a preguntar)."""
        self._exigir_grupo()
        emps = self.env['hr.employee'].browse([int(i) for i in emp_ids]).exists()
        for emp in emps:
            if no_usa and emp.ferba_controla_asistencia:
                # sudo: solo estos dos campos, y la puerta es el grupo de arriba.
                emp.sudo().write({'ferba_controla_asistencia': False, 'ferba_checa_confirmado': False})
                self._bitacora(emp, 'No usa el checador: deja de salir en la revision de asistencia (%s)'
                               % self.env.user.name)
            elif not no_usa and not emp.ferba_controla_asistencia:
                emp.sudo().write({'ferba_controla_asistencia': True, 'ferba_checa_confirmado': True})
                self._bitacora(emp, 'Vuelve a usar el checador (%s)' % self.env.user.name)
        return True

    # ------------------------------------------------------------------
    # El corte de la semana
    # ------------------------------------------------------------------
    @api.model
    def _periodo_semana(self, inicio, crear=False):
        ini = self._ini_semana(inicio)
        fin = ini + timedelta(days=6)
        Periodo = self.env['ferba.periodo']
        periodo = Periodo.search([('fecha_inicio', '=', ini), ('fecha_fin', '=', fin)], limit=1)
        if not periodo and crear:
            if ini.month == fin.month:
                nombre = 'Semana %d-%d %s %d' % (ini.day, fin.day, MESES[fin.month - 1], fin.year)
            else:
                nombre = 'Semana %d %s - %d %s %d' % (ini.day, MESES[ini.month - 1], fin.day,
                                                      MESES[fin.month - 1], fin.year)
            periodo = Periodo.create({'name': nombre, 'fecha_inicio': ini, 'fecha_fin': fin})
        return ini, fin, periodo

    @api.model
    def revision_aprobar_semana(self, inicio):
        """Aprueba la semana para la contadora: la cierra con candado."""
        self._exigir_grupo()
        hoy = self._hoy()
        ini, fin, periodo = self._periodo_semana(inicio)
        if fin >= hoy:
            raise UserError('La semana termina el %s: se aprueba cuando ya paso.' % _dia_txt(fin))
        casos = self._casos(ini, fin)
        pendientes = sum(len(casos[k]) for k in ('sin_salida', 'cadenas', 'largas', 'no_checo'))
        if pendientes:
            raise UserError('Faltan %d casos de esta semana en "Por revisar".' % pendientes)
        if casos['quien']:
            raise UserError('Falta decidir si %d personas deben checar (al final de "Por revisar").'
                            % len(casos['quien']))
        checan, _dudosos = self._checadores()
        Dia = self.env['ferba.asistencia.dia']
        Dia.generar_periodo(ini, fin, checan.ids)
        # El corte impreso sale de estas filas: solo quien checa. Solo se tocan las
        # empresas que estan activas: las filas de otra empresa (FFB) no son de
        # quien aprueba, y antes se borraban aqui y el cron de la noche las volvia
        # a crear.
        Dia.search([('fecha', '>=', ini), ('fecha', '<=', fin),
                    ('company_id', 'in', self.env.companies.ids),
                    ('employee_id', 'not in', checan.ids)]).unlink()
        ini, fin, periodo = self._periodo_semana(ini, crear=True)
        periodo.action_cerrar()
        return True

    @api.model
    def revision_reabrir_semana(self, inicio):
        self._exigir_grupo()
        _i, _f, periodo = self._periodo_semana(inicio)
        if periodo:
            periodo.action_reabrir()
        return True

    @api.model
    def revision_imprimir_semana(self, inicio):
        self._exigir_grupo()
        _i, _f, periodo = self._periodo_semana(inicio)
        if not periodo:
            raise UserError('Primero aprueba la semana.')
        return self.env.ref('ferba_asistencia.action_report_cierre_periodo').report_action(periodo)

    @api.model
    def revision_excel_semana(self, inicio):
        """El cierre de la semana aprobada en Excel: lo mismo que el impreso
        (Resumen), la tabla persona x dia de la pantalla (Por dia) y cada marca
        con su entrada y salida (Marcas). Devuelve {nombre, datos (base64)}."""
        self._exigir_grupo()
        ini, fin, periodo = self._periodo_semana(inicio)
        if not periodo or periodo.estado != 'cerrado':
            raise UserError('Primero aprueba la semana.')
        semana = self.revision_semana(str(ini))
        tz = self._tz()
        emp_ids = [f['emp_id'] for f in semana['filas']]
        atts = self.env['hr.attendance'].search([
            ('employee_id', 'in', emp_ids),
            ('check_in', '>=', self._a_utc(ini, '00:00', tz)),
            ('check_in', '<', self._a_utc(fin + timedelta(days=1), '00:00', tz)),
        ], order='check_in')
        marcas = []
        for a in atts.sorted(lambda x: ((x.employee_id.name or '').lower(), x.check_in)):
            ent = self._loc(a.check_in, tz)
            sal = self._loc(a.check_out, tz) if a.check_out and not a.ferba_salida_olvidada else None
            marcas.append({
                'empleado': a.employee_id.name, 'fecha': ent.date(), 'dia': DIAS[ent.weekday()],
                'entrada': ent.replace(tzinfo=None), 'salida': sal and sal.replace(tzinfo=None),
                'horas': a.worked_hours if sal else None,
            })
        empleados = []
        for r in periodo._resumen_empleados():
            fila = dict(r, empleado=r['empleado'].name)
            empleados.append(fila)
        datos = {
            'empresa': ', '.join(self.env.companies.mapped('name')),
            'periodo': periodo.name,
            'rango': 'Del %s al %s' % (_dia_txt(ini) + ' %d' % ini.year, _dia_txt(fin) + ' %d' % fin.year),
            'titulo_semana': semana['titulo'],
            'aprobada': 'Aprobada por %s' % (periodo.cerrado_por.name or '') if periodo.cerrado_por else 'Aprobada',
            'zona': tz.zone,
            'resumen': {
                'laborables': periodo.resumen_laborables, 'ausencias': periodo.resumen_ausencias,
                'incompletos': periodo.resumen_incompletos, 'cumplimiento': periodo.resumen_cumplimiento,
            },
            'empleados': empleados,
            'dias': semana['dias'],
            'filas': semana['filas'],
            'marcas': marcas,
        }
        return {'nombre': 'Cierre de asistencia - %s.xlsx' % periodo.name,
                'datos': base64.b64encode(construir_xlsx(datos)).decode()}
