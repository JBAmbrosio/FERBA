# -*- coding: utf-8 -*-
"""Lista de asistencia por periodo (una fila por empleado y dia).

El checador NO crea fila cuando alguien no marca, asi que un dia faltante es
invisible en hr.attendance. Este modelo reconstruye el periodo COMPLETO: por
cada empleado y cada dia cruza su HORARIO (horas esperadas) contra sus MARCAS
(horas trabajadas) y sus PERMISOS/FESTIVOS, y clasifica el dia. Asi RH ve de un
vistazo quien NO marco (ausente) y quien marco a medias (incompleto), que es lo
que falta para una lista de nomina correcta.

Se llena con el asistente "Generar periodo" (o se puede automatizar). Las filas
se reescriben por (empleado, dia): regenerar no duplica.

LLEGAR ANTES NO CUENTA (Jennifer, RH, 22-dic-2026): las horas cuentan desde la
hora de entrada de su horario. Quien entra a las 8 y checa a las 7 no suma esa
hora (antes se iba completa a "Extra"). Lo que checo antes de su hora queda a la
vista (horas_antes) y RH puede autorizarlo todo o una parte por dia
(antes_autorizado); regenerar no borra esa decision. Las marcas no se tocan.
Lo que pasa DESPUES de su hora de salida sigue contando.

PERMISO SIN GOCE (31-dic-2026): el dia que cubre un permiso aprobado cuyo tipo
esta marcado "Sin goce de sueldo en el corte" sale como sin_goce: no suma horas
(no se paga) y tampoco es falta. Los demas permisos siguen pagando las esperadas.
"""

from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models

from .hr_attendance import tz_operacion

# Trabajo menos que esta fraccion de lo esperado (y marco algo) = jornada corta.
FRACCION_CORTA = 0.75
# Menos de esto antes de su hora (redondeos del checador) no se muestra ni se descuenta.
MIN_ANTES = 1.0 / 60


def hora_float(h):
    """8.5 -> time(8, 30)."""
    minutos = int(round((h or 0.0) * 60))
    minutos = min(max(minutos, 0), 24 * 60 - 1)
    return time(minutos // 60, minutos % 60)


def inicio_horario(cal, fecha):
    """Hora (float) en que empieza la jornada de ese calendario ese dia, o None si
    ese dia no tiene horario (descanso) o el horario es flexible."""
    if not cal or getattr(cal, 'flexible_hours', False):
        return None
    semana = None
    if getattr(cal, 'two_weeks_calendar', False):
        try:
            semana = str(cal.env['resource.calendar.attendance'].get_week_type(fecha))
        except Exception:  # pragma: no cover - API de semanas alternas cambiante
            semana = None
    horas = [l.hour_from for l in cal.attendance_ids
             if not getattr(l, 'display_type', False)
             and getattr(l, 'day_period', '') != 'lunch'
             and not getattr(l, 'duration_based', False)
             and int(l.dayofweek) == fecha.weekday()
             and (semana is None or not l.week_type or str(l.week_type) == semana)]
    return min(horas) if horas else None


class FerbaAsistenciaDia(models.Model):
    _name = 'ferba.asistencia.dia'
    _description = 'Asistencia por dia (lista de periodo)'
    _order = 'fecha desc, employee_id'
    _rec_name = 'employee_id'

    fecha = fields.Date(string='Dia', required=True, index=True)
    employee_id = fields.Many2one('hr.employee', string='Empleado',
                                  required=True, index=True, ondelete='cascade')
    department_id = fields.Many2one('hr.department', string='Departamento',
                                    related='employee_id.department_id', store=True)
    company_id = fields.Many2one('res.company', string='Empresa',
                                 related='employee_id.company_id', store=True)

    horas_esperadas = fields.Float(string='Esperadas', digits=(16, 2))
    horas_checadas = fields.Float(
        string='Checadas', digits=(16, 2),
        help='Todo lo que marco el checador ese dia, desde que llego.')
    horas_antes = fields.Float(
        string='Antes de su hora', digits=(16, 2),
        help='De lo checado, lo que fue antes de la hora de entrada de su horario. '
             'No cuenta, salvo lo que RH autorice.')
    horas_trabajadas = fields.Float(
        string='Trabajadas', digits=(16, 2),
        help='Las que cuentan: lo checado menos lo que fue antes de su hora de '
             'entrada, mas lo que RH autorizo de eso.')
    horas_permiso = fields.Float(string='Permiso', digits=(16, 2))
    num_marcas = fields.Integer(string='Marcas')
    abierta = fields.Boolean(string='Marca abierta',
                             help='Alguna marca del dia quedo sin salida.')
    diferencia = fields.Float(string='Diferencia', digits=(16, 2),
                              compute='_compute_diferencia', store=True,
                              help='Trabajadas + permiso - esperadas.')

    estado = fields.Selection(
        selection=[
            ('presente', 'Presente'),
            ('corta', 'Jornada corta'),
            ('incompleto', 'Incompleto (sin salida)'),
            ('ausente', 'Ausente (no marco)'),
            ('permiso', 'Permiso'),
            ('sin_goce', 'Sin goce de sueldo'),
            ('festivo', 'Festivo'),
            ('descanso', 'Descanso'),
        ],
        string='Estado', index=True)

    # Lo que RH decidio de un dia "ausente". Regenerar el periodo NO lo borra
    # (generar_periodo solo reescribe las columnas de arriba).
    revision = fields.Selection(
        selection=[('falta', 'Falta'), ('justificada', 'Justificada')],
        string='Revision de RH', index=True, copy=False)
    revision_nota = fields.Char(string='Motivo', copy=False)
    revision_por = fields.Many2one('res.users', string='Revisado por', readonly=True, copy=False)
    revision_el = fields.Datetime(string='Revisado el', readonly=True, copy=False)

    # Cuanto de lo que llego antes de su hora autorizo RH. Igual que revision,
    # regenerar el periodo NO lo borra. Nunca cuenta mas de lo que de verdad llego
    # antes (si luego se corrige la marca, se toma el menor).
    antes_autorizado = fields.Float(string='Antes autorizado', digits=(16, 2), copy=False)
    antes_nota = fields.Char(string='Motivo (antes de su hora)', copy=False)
    antes_por = fields.Many2one('res.users', string='Autorizado por', readonly=True, copy=False)
    antes_el = fields.Datetime(string='Autorizado el', readonly=True, copy=False)

    _empleado_dia_unico = models.Constraint(
        'unique(employee_id, fecha)',
        'Ya existe el renglon de ese empleado en ese dia.',
    )

    def _antes_pendiente(self):
        """Lo que llego antes de su hora y NO se autorizo (no cuenta)."""
        self.ensure_one()
        pend = (self.horas_antes or 0.0) - min(self.antes_autorizado or 0.0, self.horas_antes or 0.0)
        return pend if pend >= MIN_ANTES else 0.0

    @api.depends('horas_trabajadas', 'horas_permiso', 'horas_esperadas')
    def _compute_diferencia(self):
        for r in self:
            r.diferencia = (r.horas_trabajadas or 0.0) + (r.horas_permiso or 0.0) \
                - (r.horas_esperadas or 0.0)

    def action_ver_marcas(self):
        """Abre las marcas (hr.attendance) de ese empleado y dia."""
        self.ensure_one()
        tz = tz_operacion(self.env)
        ini = tz.localize(datetime.combine(self.fecha, datetime.min.time()))
        fin = ini + timedelta(days=1)
        ini_utc = ini.astimezone(pytz.UTC).replace(tzinfo=None)
        fin_utc = fin.astimezone(pytz.UTC).replace(tzinfo=None)
        return {
            'type': 'ir.actions.act_window',
            'name': 'Marcas del dia',
            'res_model': 'hr.attendance',
            'view_mode': 'list,form',
            'domain': [('employee_id', '=', self.employee_id.id),
                       ('check_in', '>=', fields.Datetime.to_string(ini_utc)),
                       ('check_in', '<', fields.Datetime.to_string(fin_utc))],
            'context': {'default_employee_id': self.employee_id.id},
        }

    # ------------------------------------------------------------------
    # Generacion del periodo
    # ------------------------------------------------------------------
    @api.model
    def generar_periodo(self, fecha_inicio, fecha_fin, employee_ids=None):
        """Reconstruye las filas (empleado, dia) del rango [inicio, fin].

        Devuelve cuantas filas quedaron. Es idempotente: reescribe por llave.
        """
        fecha_inicio = fields.Date.to_date(fecha_inicio)
        fecha_fin = fields.Date.to_date(fecha_fin)
        if fecha_fin < fecha_inicio:
            fecha_inicio, fecha_fin = fecha_fin, fecha_inicio

        empleados = self.env['hr.employee'].browse(employee_ids) if employee_ids \
            else self.env['hr.employee'].search([
                ('active', '=', True), ('ferba_controla_asistencia', '=', True)])
        empleados = empleados.filtered('resource_calendar_id')
        if not employee_ids:
            # Quien dejo de controlar asistencia (RH dijo "no checa") sale de la lista
            # del rango; si no, seguiria saliendo como ausente en el corte.
            self.search([('fecha', '>=', fecha_inicio), ('fecha', '<=', fecha_fin),
                         ('employee_id', 'not in', empleados.ids)]).unlink()
        if not empleados:
            return 0

        dias = []
        d = fecha_inicio
        while d <= fecha_fin:
            dias.append(d)
            d += timedelta(days=1)

        # --- Marcas del rango, agrupadas por (empleado, dia local) ---
        pad_ini = datetime.combine(fecha_inicio, datetime.min.time()) - timedelta(days=1)
        pad_fin = datetime.combine(fecha_fin, datetime.min.time()) + timedelta(days=2)
        marcas = self.env['hr.attendance'].search([
            ('employee_id', 'in', empleados.ids),
            ('check_in', '>=', fields.Datetime.to_string(pad_ini)),
            ('check_in', '<', fields.Datetime.to_string(pad_fin)),
        ])
        tz = tz_operacion(self.env)
        # Hora de entrada de su horario, en la zona del checador (como la pantalla:
        # el calendario de 38 h esta en "UTC" y aun asi sus 8:00 son las de Culiacan).
        inicios = {}

        def inicio_utc(cal, dia):
            clave = (cal.id, dia)
            if clave not in inicios:
                h = inicio_horario(cal, dia)
                inicios[clave] = None if h is None else tz.localize(
                    datetime.combine(dia, hora_float(h))).astimezone(pytz.UTC).replace(tzinfo=None)
            return inicios[clave]

        por_emp_dia = {}  # (emp_id, date) -> {'horas', 'antes', 'n', 'abierta'}
        for m in marcas:
            emp = m.employee_id
            local = pytz.UTC.localize(m.check_in).astimezone(tz)
            clave = (emp.id, local.date())
            agg = por_emp_dia.setdefault(clave, {'horas': 0.0, 'antes': 0.0, 'n': 0, 'abierta': False})
            horas = m.worked_hours or 0.0
            agg['horas'] += horas
            agg['n'] += 1
            if not m.check_out or m.ferba_salida_olvidada:
                agg['abierta'] = True
            elif horas > 0.0:
                ini = inicio_utc(emp.resource_calendar_id, local.date())
                if ini and m.check_in < ini:
                    antes = (min(m.check_out, ini) - m.check_in).total_seconds() / 3600.0
                    agg['antes'] += min(max(antes, 0.0), horas)

        # --- Permisos aprobados del rango, por (empleado, dia) ---
        # (emp_id, date) -> True si el permiso es CON goce. Un tipo marcado "Sin goce
        # de sueldo en el corte" no suma horas; si el mismo dia hay uno con goce, gana.
        permiso_dia = {}
        Leave = self.env.get('hr.leave')
        if Leave is not None:
            # sudo: RH puede no tener permisos de Ausencias y entonces las reglas
            # le esconderian vacaciones ajenas (saldrian como "no checo").
            permisos = Leave.sudo().search([
                ('employee_id', 'in', empleados.ids),
                ('state', '=', 'validate'),
                ('date_from', '<=', fields.Datetime.to_string(
                    datetime.combine(fecha_fin, datetime.max.time()))),
                ('date_to', '>=', fields.Datetime.to_string(
                    datetime.combine(fecha_inicio, datetime.min.time()))),
            ])
            for lv in permisos:
                emp = lv.employee_id
                con_goce = not lv.holiday_status_id.ferba_sin_goce
                ini = pytz.UTC.localize(lv.date_from).astimezone(tz).date()
                fin = pytz.UTC.localize(lv.date_to).astimezone(tz).date()
                dd = max(ini, fecha_inicio)
                while dd <= min(fin, fecha_fin):
                    clave = (emp.id, dd)
                    permiso_dia[clave] = permiso_dia.get(clave, False) or con_goce
                    dd += timedelta(days=1)

        # --- Horas esperadas por (calendario, dia), cacheadas ---
        cache = {}

        def esperadas_de(cal, dia):
            clave = (cal.id, dia)
            if clave in cache:
                return cache[clave]
            tz = pytz.timezone(cal.tz or 'America/Mazatlan')
            ini = tz.localize(datetime.combine(dia, datetime.min.time()))
            fin = ini + timedelta(days=1)
            base = cal.get_work_hours_count(ini, fin, compute_leaves=False)
            real = cal.get_work_hours_count(ini, fin, compute_leaves=True)
            cache[clave] = (base, real)
            return base, real

        # --- Arma/filtra las filas existentes para reescribir ---
        existentes = {}
        for r in self.search([('employee_id', 'in', empleados.ids),
                              ('fecha', '>=', fecha_inicio),
                              ('fecha', '<=', fecha_fin)]):
            existentes[(r.employee_id.id, r.fecha)] = r

        # Las semanas APROBADAS no se recalculan: lo que se llevo a nomina queda como
        # se aprobo (tambien si cambia una regla, como la de llegar antes). Para
        # recalcular una, se reabre.
        cerrados = self.env['ferba.periodo'].search([
            ('estado', '=', 'cerrado'),
            ('fecha_inicio', '<=', fecha_fin), ('fecha_fin', '>=', fecha_inicio)])

        def congelado(emp, dia):
            return any(p.fecha_inicio <= dia <= p.fecha_fin
                       and (not p.company_id or p.company_id == emp.company_id)
                       for p in cerrados)

        total = 0
        nuevos = {}
        for emp in empleados:
            cal = emp.resource_calendar_id
            for dia in dias:
                reg = existentes.get((emp.id, dia))
                if reg and cerrados and congelado(emp, dia):
                    total += 1
                    continue
                base, esperadas = esperadas_de(cal, dia)
                agg = por_emp_dia.get((emp.id, dia))
                checadas = agg['horas'] if agg else 0.0
                n = agg['n'] if agg else 0
                abierta = agg['abierta'] if agg else False
                tiene_permiso = (emp.id, dia) in permiso_dia
                # Horas que paga el permiso si no checo: las esperadas con goce, 0 sin goce.
                horas_pagadas = esperadas if permiso_dia.get((emp.id, dia)) else 0.0
                # Llegar antes solo se descuenta en dia laborable: en descanso o
                # festivo no hay hora de entrada y todo lo trabajado cuenta.
                antes = agg['antes'] if (agg and base > 0.0 and esperadas > 0.0) else 0.0
                if antes < MIN_ANTES:
                    antes = 0.0
                autorizado = min(reg.antes_autorizado or 0.0, antes) if reg else 0.0
                trabajadas = max(0.0, checadas - antes + autorizado)

                if base <= 0.0:
                    estado = 'descanso'
                    permiso_h = 0.0
                elif esperadas <= 0.0:
                    estado = 'festivo'
                    permiso_h = 0.0
                elif tiene_permiso and checadas <= 0.0:
                    estado = 'permiso' if horas_pagadas else 'sin_goce'
                    permiso_h = horas_pagadas
                elif abierta:
                    estado = 'incompleto'
                    permiso_h = horas_pagadas
                elif checadas <= 0.0:
                    estado = 'ausente'
                    permiso_h = 0.0
                elif trabajadas < esperadas * FRACCION_CORTA:
                    estado = 'corta'
                    permiso_h = horas_pagadas
                else:
                    estado = 'presente'
                    permiso_h = 0.0

                vals = {
                    'fecha': dia,
                    'employee_id': emp.id,
                    'horas_esperadas': esperadas,
                    'horas_checadas': checadas,
                    'horas_antes': antes,
                    'horas_trabajadas': trabajadas,
                    'horas_permiso': permiso_h,
                    'num_marcas': n,
                    'abierta': abierta,
                    'estado': estado,
                }
                if reg:
                    # La pantalla de revision regenera su ventana en cada carga:
                    # escribir solo lo que cambio la mantiene rapida.
                    cambios = {k: v for k, v in vals.items()
                               if k not in ('fecha', 'employee_id')
                               and (abs((reg[k] or 0.0) - v) > 0.001
                                    if isinstance(v, float) else reg[k] != v)}
                    if cambios:
                        reg.write(cambios)
                else:
                    nuevos[(emp.id, dia)] = vals
                total += 1
        self._crear_filas(nuevos, empleados)
        return total

    def _crear_filas(self, nuevos, empleados):
        """Crea las filas que faltan sin chocar con otra transaccion.

        La pantalla de revision, el cron y otra pestana pueden generar los mismos
        dias al mismo tiempo. Un INSERT normal tronaria con "ya existe el renglon";
        ON CONFLICT DO NOTHING, con el aislamiento de Odoo (REPEATABLE READ), lo
        convierte en un error de serializacion que Odoo reintenta solo, y en el
        reintento la fila ya se ve y se actualiza.
        """
        if not nuevos:
            return
        por_emp = {e.id: e for e in empleados}
        claves = list(nuevos)
        self.flush_model()
        self.env.cr.execute("""
            INSERT INTO ferba_asistencia_dia
                   (employee_id, fecha, department_id, company_id,
                    create_uid, create_date, write_uid, write_date)
            SELECT t.e, t.f, NULLIF(t.d, 0), NULLIF(t.c, 0),
                   %(uid)s, now() AT TIME ZONE 'UTC', %(uid)s, now() AT TIME ZONE 'UTC'
              FROM unnest(%(emps)s::int[], %(fechas)s::date[], %(deps)s::int[], %(cias)s::int[])
                   AS t(e, f, d, c)
            ON CONFLICT (employee_id, fecha) DO NOTHING
            RETURNING id, employee_id, fecha
        """, {
            'uid': self.env.uid,
            'emps': [k[0] for k in claves],
            'fechas': [k[1] for k in claves],
            'deps': [por_emp[k[0]].department_id.id or 0 for k in claves],
            'cias': [por_emp[k[0]].company_id.id or 0 for k in claves],
        })
        for fila_id, emp_id, fecha in self.env.cr.fetchall():
            vals = dict(nuevos[(emp_id, fecha)])
            vals.pop('fecha')
            vals.pop('employee_id')
            self.browse(fila_id).write(vals)

    # ------------------------------------------------------------------
    # Tareas automaticas (cron)
    # ------------------------------------------------------------------
    @api.model
    def cron_generar_vigente(self):
        """Regenera el mes en curso cada noche. En los primeros dias del mes,
        tambien el mes anterior (para capturar marcas tardias)."""
        hoy = fields.Date.context_today(self)
        ini_mes = hoy.replace(day=1)
        self.generar_periodo(ini_mes, hoy)
        if hoy.day <= 5:
            prev_fin = ini_mes - timedelta(days=1)
            self.generar_periodo(prev_fin.replace(day=1), prev_fin)
        return True

    @api.model
    def cron_recordatorios(self):
        """Crea un recordatorio (actividad) por cada marca que quedo SIN SALIDA
        en un dia anterior, asignado al responsable de asistencia del empleado
        (o al responsable configurado). Evita duplicados."""
        hoy = fields.Date.context_today(self)
        abiertas = self.env['hr.attendance'].search([('check_out', '=', False)])
        abiertas = abiertas.filtered(lambda a: a.check_in and a.check_in.date() < hoy)
        if not abiertas:
            return True
        tipo = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        resp = self.env['ir.config_parameter'].sudo().get_param(
            'ferba_asistencia.responsable_uid')
        resp_default = int(resp) if resp else False
        modelo_emp = self.env['ir.model']._get_id('hr.employee')
        Activity = self.env['mail.activity']
        for att in abiertas:
            emp = att.employee_id
            uid = emp.attendance_manager_id.id if emp.attendance_manager_id else resp_default
            if not uid:
                continue
            resumen = 'Asistencia sin salida del %s' % att.check_in.date()
            if Activity.search_count([('res_model', '=', 'hr.employee'),
                                      ('res_id', '=', emp.id),
                                      ('summary', '=', resumen)]):
                continue
            Activity.create({
                'activity_type_id': tipo.id if tipo else False,
                'res_model_id': modelo_emp,
                'res_id': emp.id,
                'user_id': uid,
                'summary': resumen,
                'note': 'Marco entrada el %s y no registro salida. Corrige o '
                        'cierra la marca.' % fields.Datetime.to_string(att.check_in),
                'date_deadline': hoy,
            })
        return True
