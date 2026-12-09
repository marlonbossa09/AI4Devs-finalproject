"""M1-11 a M1-13 — gestión de su equipo por el supervisor (``/api/v1/equipo/integrantes``), con FastAPI y PostgreSQL reales y el rol de provisión de pruebas.

Cubre: quién puede (solo un supervisor con acceso efectivo, sobre SU equipo), crear un colaborador (sin elegir rol, equipo ni fecha), emitir su código de primer acceso (una sola vez, sin caché, y canjeable por el flujo normal),
finalizar su pertenencia (fecha futura, sin borrar nada), lo ajeno o inexistente como 404, CSRF y sesión, y la auditoría sin secretos. Destructivas solo sobre ``smartwork_test``.
"""

import json
from datetime import timedelta

from sqlalchemy import text

from app.db import get_owner_engine
from tests.fabricas import crear_equipo, crear_identidad, crear_organizacion, crear_persona, crear_pertenencia, hoy
from tests.utiles_http import API, cabeceras, iniciar_sesion, nuevo_cliente

CLAVE = "contraseña-de-prueba-123"
H = hoy()


def mundo() -> dict:
    """Un equipo T (supervisor, un colaborador) y otro equipo U de la MISMA organización con su propio supervisor y colaborador."""
    with get_owner_engine().begin() as c:
        org = crear_organizacion(c)
        t, u = crear_equipo(c, org, "Equipo T"), crear_equipo(c, org, "Equipo U")
        personas = {}
        for nombre, equipo, rol in (("supt", t, "supervisor"), ("colt", t, "colaborador"), ("supu", u, "supervisor"), ("colu", u, "colaborador")):
            personas[nombre] = crear_persona(c, nombre)
            crear_pertenencia(c, personas[nombre], equipo, rol, desde=H - timedelta(days=60))
            crear_identidad(c, personas[nombre], nombre, CLAVE)
        personas["equipo_t"] = t
    return personas


def entrar(identificador: str):
    cliente = nuevo_cliente()
    r = iniciar_sesion(cliente, identificador, CLAVE)
    assert r.status_code == 201, r.text
    return cliente, r.json()["csrf_token"]


def crear(sesion, nombre="Nueva Persona", identificador="nueva.persona", **extra):
    cliente, csrf = sesion
    return cliente.post(f"{API}/gestion-equipo/integrantes", json={"nombre": nombre, "identificador_acceso": identificador, **extra}, headers=cabeceras(csrf))


def sql(consulta, **p):
    with get_owner_engine().connect() as c:
        return c.execute(text(consulta), p).all()


def test_el_supervisor_crea_un_colaborador_de_su_equipo_desde_hoy_sin_contrasena():
    m = mundo()
    r = crear(entrar("supt"))
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    c = r.json()
    assert set(c) == {"persona_id", "nombre", "rol", "desde"} and c["rol"] == "colaborador" and c["desde"] == H.isoformat()
    fila = sql("select p.rol, p.equipo_id, p.desde, p.hasta_exclusivo, i.hash_contrasena from pertenencia p join identidad i on i.persona_id = p.persona_id where p.persona_id = :p", p=c["persona_id"])
    assert fila[0].rol == "colaborador" and fila[0].equipo_id == m["equipo_t"] and fila[0].hasta_exclusivo is None and fila[0].hash_contrasena is None


def test_quien_llama_no_puede_elegir_rol_equipo_ni_fecha():
    mundo()
    sesion = entrar("supt")
    for campo in ({"rol": "supervisor"}, {"equipo_id": "00000000-0000-4000-8000-000000000001"}, {"desde": "2020-01-01"}):
        assert crear(sesion, identificador="x" + str(len(campo)), **campo).status_code == 400
    assert sql("select count(*) from identidad where identificador_acceso like 'x%'")[0][0] == 0


def test_solo_un_supervisor_con_sesion_csrf_y_origen_puede_crear():
    mundo()
    assert crear((nuevo_cliente(), "x")).status_code == 401
    assert crear(entrar("colt")).status_code == 403                                  # un colaborador no gestiona el equipo
    cliente, _ = entrar("supt")
    assert cliente.post(f"{API}/gestion-equipo/integrantes", json={"nombre": "A", "identificador_acceso": "a.b"}, headers={"Origin": "https://testserver"}).status_code == 400      # sin CSRF
    assert cliente.post(f"{API}/gestion-equipo/integrantes", json={"nombre": "A", "identificador_acceso": "a.b"}, headers={"X-CSRF-Token": "x", "Origin": "https://otro.example"}).status_code == 400
    assert sql("select count(*) from identidad where identificador_acceso = 'a.b'")[0][0] == 0


def test_un_identificador_repetido_y_los_textos_vacios_se_rechazan_sin_dejar_nada():
    mundo()
    sesion = entrar("supt")
    assert crear(sesion, identificador="repetida").status_code == 201
    assert crear(sesion, identificador="REPETIDA ").status_code == 409                 # se normaliza: no distingue mayúsculas ni espacios exteriores
    assert crear(sesion, nombre="  ", identificador="otra").status_code == 422
    assert crear(sesion, identificador="").status_code == 422
    assert crear(sesion, identificador="x" * 300).status_code == 422
    assert sql("select count(*) from identidad where identificador_acceso in ('otra', '')")[0][0] == 0


def test_el_codigo_de_primer_acceso_se_muestra_una_vez_no_se_guarda_en_claro_y_se_canjea_por_el_flujo_normal():
    mundo()
    sup = entrar("supt")
    persona = crear(sup, identificador="canje.uno").json()["persona_id"]
    r = sup[0].post(f"{API}/gestion-equipo/integrantes/{persona}/codigo-primer-acceso", headers=cabeceras(sup[1]))
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store" and set(r.json()) == {"codigo", "caduca_en"}
    codigo = r.json()["codigo"]
    assert len(codigo) >= 16
    # ni el código ni su forma sin guiones están en la base ni en la auditoría: solo su HMAC
    textos = json.dumps([[str(x) for x in f] for f in sql("select hash_codigo, emitido_por from codigo_unico")] + [[json.dumps(f[0])] for f in sql("select valor_nuevo from auditoria")])
    assert codigo not in textos and codigo.replace("-", "") not in textos
    canje = nuevo_cliente().post(f"{API}/acceso/primer-acceso", json={"identificador_acceso": "canje.uno", "codigo": codigo, "contrasena_nueva": "otra-contraseña-larga-1"}, headers={"Origin": "https://testserver"})
    assert canje.status_code == 204
    assert iniciar_sesion(nuevo_cliente(), "canje.uno", "otra-contraseña-larga-1").json()["rol_vigente"] == "colaborador"
    # el código ya se usó: una persona con la contraseña establecida no admite otro de primer acceso
    assert sup[0].post(f"{API}/gestion-equipo/integrantes/{persona}/codigo-primer-acceso", headers=cabeceras(sup[1])).status_code == 400


def test_un_codigo_nuevo_invalida_el_pendiente_anterior():
    mundo()
    sup = entrar("supt")
    persona = crear(sup, identificador="dos.codigos").json()["persona_id"]
    primero = sup[0].post(f"{API}/gestion-equipo/integrantes/{persona}/codigo-primer-acceso", headers=cabeceras(sup[1])).json()["codigo"]
    segundo = sup[0].post(f"{API}/gestion-equipo/integrantes/{persona}/codigo-primer-acceso", headers=cabeceras(sup[1])).json()["codigo"]
    assert primero != segundo
    usar = lambda codigo: nuevo_cliente().post(f"{API}/acceso/primer-acceso", json={"identificador_acceso": "dos.codigos", "codigo": codigo, "contrasena_nueva": "contraseña-larga-123"}, headers={"Origin": "https://testserver"}).status_code
    assert usar(primero) == 400 and usar(segundo) == 204


def test_lo_ajeno_inexistente_o_que_no_es_un_colaborador_de_mi_equipo_es_un_404_y_un_colaborador_recibe_403():
    m = mundo()
    sup = entrar("supt")
    for destino in (str(m["colu"]), str(m["supt"]), "00000000-0000-4000-8000-000000000001"):       # de otro equipo, el propio supervisor, inexistente
        assert sup[0].post(f"{API}/gestion-equipo/integrantes/{destino}/codigo-primer-acceso", headers=cabeceras(sup[1])).status_code in (404, 403), destino
    for destino in (str(m["colu"]), "00000000-0000-4000-8000-000000000001"):
        assert sup[0].post(f"{API}/gestion-equipo/integrantes/{destino}/finalizacion", headers=cabeceras(sup[1])).status_code == 404
        assert sup[0].post(f"{API}/gestion-equipo/integrantes/{destino}/codigo-primer-acceso", headers=cabeceras(sup[1])).status_code == 404
    col = entrar("colt")
    assert col[0].post(f"{API}/gestion-equipo/integrantes/{m['colt']}/finalizacion", headers=cabeceras(col[1])).status_code == 403
    assert sql("select hasta_exclusivo from pertenencia where persona_id = :p", p=m["colu"])[0][0] is None          # nada de lo ajeno cambió


def test_finalizar_una_pertenencia_surte_efecto_manana_conserva_el_historial_y_el_supervisor_no_se_finaliza_a_si_mismo():
    m = mundo()
    sup = entrar("supt")
    r = sup[0].post(f"{API}/gestion-equipo/integrantes/{m['colt']}/finalizacion", headers=cabeceras(sup[1]))
    assert r.status_code == 200 and r.json() == {"persona_id": str(m["colt"]), "fecha_efectiva": (H + timedelta(days=1)).isoformat()}
    assert sql("select hasta_exclusivo from pertenencia where persona_id = :p", p=m["colt"])[0][0] == H + timedelta(days=1)
    assert sql("select count(*) from persona where id = :p", p=m["colt"])[0][0] == 1                                     # no se borra a nadie
    assert sup[0].post(f"{API}/gestion-equipo/integrantes/{m['supt']}/finalizacion", headers=cabeceras(sup[1])).status_code == 403
    assert sql("select hasta_exclusivo from pertenencia where persona_id = :p", p=m["supt"])[0][0] is None


def test_cada_operacion_deja_una_entrada_de_auditoria_de_provision_con_el_supervisor_y_sin_secretos():
    m = mundo()
    sup = entrar("supt")
    persona = crear(sup, identificador="auditada").json()["persona_id"]
    sup[0].post(f"{API}/gestion-equipo/integrantes/{persona}/codigo-primer-acceso", headers=cabeceras(sup[1]))
    sup[0].post(f"{API}/gestion-equipo/integrantes/{persona}/finalizacion", headers=cabeceras(sup[1]))
    filas = sql("select tipo_autor, referencia_provision, operacion, valor_nuevo from auditoria where referencia_provision like :r order by id", r=f"operador:supervisor:{m['supt']}|%")
    assert len(filas) >= 3 and all(f.tipo_autor == "provision" and f.referencia_provision.startswith(f"operador:supervisor:{m['supt']}|invocacion:") for f in filas)
    assert not any("contrasena" in json.dumps(f.valor_nuevo).lower() or "hash" in json.dumps(f.valor_nuevo).lower() for f in filas)
