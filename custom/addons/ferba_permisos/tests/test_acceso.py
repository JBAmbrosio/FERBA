# -*- coding: utf-8 -*-
from datetime import timedelta

from freezegun import freeze_time

from odoo.exceptions import AccessError
from odoo.tests import tagged

from ..models import config
from .comun import HOY, IP_FUERA, IP_OFICINA, NIP, ComunPermisos


@tagged('post_install', '-at_install')
class TestAcceso(ComunPermisos):

    def entrar(self, emp=None, nip=NIP, ip=IP_OFICINA, liga=None):
        emp = self.emp if emp is None else emp
        return self.Acceso._autenticar(emp.id if emp else None, nip, ip=ip,
                                       navegador='pruebas', token_liga=liga)

    def ultimo(self):
        return self.Acceso.search([], order='id desc', limit=1)

    # ---------------------------------------------------------------- red
    def test_entra_desde_la_oficina(self):
        r = self.entrar()
        self.assertTrue(r.ok)
        self.assertEqual(r.empleado, self.emp)
        self.assertEqual(r.acceso.resultado, 'entrada')
        self.assertEqual(r.acceso.ip, IP_OFICINA)
        self.assertEqual(r.acceso.company_id, self.emp.company_id)

    def test_fuera_de_la_red_no_entra_ni_con_nip_bueno(self):
        r = self.entrar(ip=IP_FUERA)
        self.assertFalse(r.ok)
        self.assertEqual(self.ultimo().resultado, 'fuera_de_red')

    def test_red_abierta_entra_de_cualquier_lado(self):
        config.guardar(self.env, {'abierta': True})
        self.assertTrue(self.entrar(ip=IP_FUERA).ok)

    # ------------------------------------------------------- quien entra
    def test_nombre_no_valido_mensaje_generico(self):
        for emp_id in (None, 0, 'abc', 999999):
            r = self.Acceso._autenticar(emp_id, NIP, ip=IP_OFICINA)
            self.assertFalse(r.ok)
            self.assertEqual(r.mensaje, 'Revisa tu nombre y tu NIP.')
            self.assertEqual(self.ultimo().resultado, 'empleado_invalido')

    def test_sin_nip_o_archivado_no_es_elegible(self):
        self.assertFalse(self.entrar(emp=self.emp_sin_nip, nip='').ok)
        self.assertEqual(self.ultimo().resultado, 'empleado_invalido')
        self.emp.active = False
        r = self.entrar()
        self.assertFalse(r.ok)
        self.assertEqual(r.mensaje, 'Revisa tu nombre y tu NIP.')

    def test_filtro_por_empresa(self):
        otra = self.env['res.company'].create({'name': 'Otra empresa pruebas'})
        config.guardar(self.env, {'empresa_ids': [otra.id]})
        self.assertFalse(self.entrar().ok)
        config.guardar(self.env, {'empresa_ids': [otra.id, self.empresa.id]})
        self.assertTrue(self.entrar().ok)

    # --------------------------------------------------------- bloqueo
    @freeze_time(HOY)
    def test_bloqueo_por_nip_malo_y_vencimiento(self):
        for i in range(1, 5):
            r = self.entrar(nip='0000')
            self.assertFalse(r.ok)
            self.assertIn('Te queda%s %d intento' % ('' if 5 - i == 1 else 'n', 5 - i), r.mensaje)
        r = self.entrar(nip='0000')
        self.assertIn('se bloqueó', r.mensaje)
        self.assertIn('Intenta en 15 minutos', r.mensaje, 'el bloqueo configurado, no uno de mas')
        bloqueo = self.ultimo()
        self.assertTrue(bloqueo.bloquea)
        self.assertEqual(self.Acceso._bloqueado_hasta(self.emp), bloqueo.bloqueado_hasta)
        # Bloqueado: ni con el NIP bueno.
        r = self.entrar()
        self.assertFalse(r.ok)
        self.assertEqual(self.ultimo().resultado, 'bloqueado')
        # El aviso llego a RH (responsable del tipo) en el chatter del empleado.
        nota = self.emp.message_ids.filtered(lambda m: 'NIP incorrectos seguidos' in (m.body or ''))
        self.assertTrue(nota)
        self.assertIn(self.rh.partner_id, nota[0].partner_ids)
        with freeze_time(bloqueo.bloqueado_hasta - timedelta(seconds=59)):
            self.assertIn('Intenta en 1 minuto o', self.entrar().mensaje)
        with freeze_time(bloqueo.bloqueado_hasta - timedelta(minutes=14, seconds=1)):
            self.assertIn('Intenta en 15 minutos', self.entrar().mensaje)
        with freeze_time(bloqueo.bloqueado_hasta + timedelta(seconds=1)):
            self.assertTrue(self.entrar().ok)

    def test_una_entrada_buena_reinicia_la_cuenta(self):
        for _ in range(4):
            self.entrar(nip='1')
        self.assertTrue(self.entrar().ok)
        for _ in range(4):
            r = self.entrar(nip='1')
        self.assertNotIn('se bloqueó', r.mensaje)
        self.assertIn('Te queda 1 intento', r.mensaje)

    def test_desbloqueo_por_rh(self):
        for _ in range(5):
            self.entrar(nip='1')
        self.assertTrue(self.emp.with_user(self.rh).ferba_permisos_bloqueado_hasta)
        self.emp.with_user(self.rh).action_ferba_permisos_desbloquear()
        self.assertFalse(self.emp.with_user(self.rh).ferba_permisos_bloqueado_hasta)
        self.assertEqual(self.ultimo().resultado, 'desbloqueo')
        self.assertEqual(self.ultimo().usuario_id, self.rh)
        self.assertTrue(self.entrar().ok)

    def test_bloqueo_por_computadora(self):
        config.guardar(self.env, {'intentos_ip': 3})
        self.Acceso._autenticar(999999, NIP, ip=IP_OFICINA)
        self.entrar(emp=self.emp_utc, nip='1')
        self.entrar(nip='1')
        r = self.entrar()
        self.assertFalse(r.ok)
        self.assertEqual(self.ultimo().resultado, 'bloqueado_ip')
        # Otra computadora de la oficina sigue entrando.
        self.assertTrue(self.entrar(ip='10.20.30.41').ok)

    # ------------------------------------------------------- liga personal
    def test_liga_personal_entra_desde_fuera_y_pide_nip(self):
        self.emp.with_user(self.rh).action_ferba_permisos_generar_liga()
        token = self.emp.sudo().ferba_permisos_token
        self.assertTrue(token and len(token) >= 30)
        self.assertIn('/permisos/l/' + token, self.emp.with_user(self.rh).ferba_permisos_liga)
        self.assertFalse(self.entrar(ip=IP_FUERA, liga=token, nip='0').ok)
        r = self.entrar(emp=self.emp_utc, ip=IP_FUERA, liga=token)
        self.assertTrue(r.ok)
        self.assertEqual(r.empleado, self.emp, 'con liga manda la liga, no el id que llegue')
        self.assertTrue(r.acceso.liga_personal)

    def test_liga_cambiada_o_quitada_ya_no_sirve(self):
        emp_rh = self.emp.with_user(self.rh)
        emp_rh.action_ferba_permisos_generar_liga()
        vieja = self.emp.sudo().ferba_permisos_token
        emp_rh.action_ferba_permisos_generar_liga()
        self.assertFalse(self.entrar(ip=IP_FUERA, liga=vieja).ok)
        self.assertEqual(self.ultimo().resultado, 'liga_invalida')
        emp_rh.action_ferba_permisos_quitar_liga()
        self.assertFalse(self.emp.sudo().ferba_permisos_token)

    # ---------------------------------------------------- equipo registrado
    def test_equipo_verificado_entra_sin_depender_de_la_red(self):
        r = self.Acceso._autenticar(self.emp.id, NIP, ip=IP_FUERA, navegador='FerbaChecador/1.2.0',
                                    canal='tableta', equipo='Tableta entrada',
                                    equipo_verificado=True)
        self.assertTrue(r.ok)
        self.assertEqual((r.acceso.canal, r.acceso.equipo, r.acceso.liga_personal),
                         ('tableta', 'Tableta entrada', False))
        # Sin la verificacion del equipo, la misma IP de fuera no entra.
        r = self.Acceso._autenticar(self.emp.id, NIP, ip=IP_FUERA, canal='tableta',
                                    equipo='Tableta entrada')
        self.assertFalse(r.ok)
        self.assertEqual(r.acceso.resultado, 'fuera_de_red')

    def test_equipo_verificado_sigue_las_demas_reglas(self):
        r = self.Acceso._autenticar(self.emp_sin_nip.id, '', ip=IP_FUERA, canal='tableta',
                                    equipo_verificado=True)
        self.assertEqual((r.ok, r.mensaje, r.acceso.resultado),
                         (False, 'Revisa tu nombre y tu NIP.', 'empleado_invalido'))
        for _ in range(5):
            r = self.Acceso._autenticar(self.emp.id, '0', ip=IP_FUERA, canal='tableta',
                                        equipo_verificado=True)
        self.assertTrue(r.acceso.bloquea, 'el bloqueo por NIP malo rige igual en la tableta')
        r = self.Acceso._autenticar(self.emp.id, NIP, ip=IP_FUERA, canal='tableta',
                                    equipo_verificado=True)
        self.assertEqual((r.ok, r.acceso.resultado), (False, 'bloqueado'))

    def test_los_rechazos_traen_su_fila_de_la_bitacora(self):
        r = self.entrar(nip='0000')
        self.assertEqual((r.acceso.resultado, r.acceso.bloquea), ('nip_malo', False))
        self.assertEqual(r.acceso, self.ultimo())

    def test_solo_rh_maneja_ligas_y_bloqueos(self):
        emp = self.emp.with_user(self.oficinista)
        for accion in ('action_ferba_permisos_generar_liga', 'action_ferba_permisos_quitar_liga',
                       'action_ferba_permisos_desbloquear'):
            with self.assertRaises(AccessError):
                getattr(emp, accion)()
