"""Adaptador de generación con OPENROUTER (``GeneradorOpenRouter``), probado SIN red: con un transporte simulado. Ninguna prueba llama a OpenRouter ni a ningún servicio externo, y la clave que se usa es ficticia.

Cubre: respuesta válida (con y sin cercas de código), lista de modelos (uno: ``model``; varios: ``models``; más de tres, rechazada), clave y modelo no admitidos, servicio limitado o caído, plazo agotado, cuerpo con error o sin contenido,
destino fijo y cabeceras, ausencia de la clave en representaciones y errores, y la configuración (explícita, solo en desarrollo y desactivada por defecto). Datos siempre FICTICIOS.
"""

import json
from datetime import date

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.modulos.informes import generador_openrouter
from app.modulos.informes.generacion import (
    ActividadParaGenerar, EntradaDeGeneracion, GeneradorNoConfigurado, GeneradorNoDisponible, HechoParaGenerar, TiempoAgotado, VERSION_DEL_CONTRATO,
)
from app.modulos.informes.generador_openrouter import ANFITRION, GeneradorOpenRouter, RUTA_CHAT
from app.modulos.informes.validacion import validar_salida

CLAVE_FICTICIA = "sk-or-v1-clave-ficticia-de-prueba-0000"


def entrada() -> EntradaDeGeneracion:
    metricas = {"avances": 1, "jornadas_con_registros": 1, "actividades_con_registros": 1, "actividades_por_origen": {"planificadas": 1, "no_planificadas": 0, "origen_no_disponible": 0},
                "actividades_con_bloqueo": 0, "actividades_por_estado_al_corte": {"pendiente": 0, "en_progreso": 1, "bloqueada": 0, "completada": 0, "estado_no_disponible": 0}}
    return EntradaDeGeneracion(
        version=VERSION_DEL_CONTRATO, tipo="individual", idioma="es", desde=date(2026, 11, 13), hasta=date(2026, 11, 19), alias="Persona 1",
        actividades=(ActividadParaGenerar("A1", "completa", "Preparar el informe", True),),
        hechos=(HechoParaGenerar("H1", date(2026, 11, 19), "A1", "En progreso", "Avancé con el borrador", None),), metricas=metricas)


def respuesta(contenido, usos=(11, 22)) -> bytes:
    cuerpo = {"choices": [{"message": {"role": "assistant", "content": contenido}}]}
    if usos:
        cuerpo["usage"] = {"prompt_tokens": usos[0], "completion_tokens": usos[1]}
    return json.dumps(cuerpo).encode()


VALIDA = json.dumps({"secciones": [{"texto": "Persona 1 registró 1 avance en 1 jornadas, sobre 1 actividades.", "refs": ["H1"]}]})


class Falso:
    """Transporte simulado: recuerda lo enviado y responde con el estado y el cuerpo pedidos (o lanza lo pedido)."""

    def __init__(self, estado=200, cuerpo=None, lanza=None):
        self.estado, self.cuerpo, self.lanza, self.llamadas = estado, respuesta(VALIDA) if cuerpo is None else cuerpo, lanza, []

    def __call__(self, anfitrion, ruta, cuerpo_bytes, cabeceras, plazo):
        self.llamadas.append((anfitrion, ruta, json.loads(cuerpo_bytes), cabeceras, plazo))
        if self.lanza:
            raise self.lanza
        return self.estado, self.cuerpo


def generar(transporte, modelo="m1:free", e=None):
    return GeneradorOpenRouter(CLAVE_FICTICIA, modelo, 30, transporte=transporte).generar(e or entrada())


def test_una_respuesta_valida_se_completa_con_la_version_y_el_uso_y_la_validacion_del_dominio_la_acepta():
    e, falso = entrada(), Falso()
    bruta = generar(falso, e=e)
    assert bruta["version"] == VERSION_DEL_CONTRATO and bruta["uso"] == {"tokens_entrada": 11, "tokens_salida": 22}
    assert validar_salida(bruta, e).secciones[0].refs == ("H1",)               # el adaptador no valida el contenido: lo hace SIEMPRE el dominio


def test_una_respuesta_con_cercas_de_codigo_se_interpreta_igual():
    assert generar(Falso(cuerpo=respuesta("```json\n" + VALIDA + "\n```")))["secciones"][0]["refs"] == ["H1"]


def test_el_destino_es_fijo_y_la_clave_solo_viaja_en_la_cabecera_de_autorizacion():
    falso = Falso()
    generar(falso)
    anfitrion, ruta, enviado, cabeceras, plazo = falso.llamadas[0]
    assert (anfitrion, ruta, plazo) == (ANFITRION, RUTA_CHAT, 30.0) and anfitrion == "openrouter.ai"
    assert cabeceras["Authorization"] == f"Bearer {CLAVE_FICTICIA}"
    assert CLAVE_FICTICIA not in json.dumps(enviado)                              # nunca en el cuerpo ni, por tanto, en el mensaje del modelo
    assert enviado["temperature"] == 0 and enviado["stream"] is False


def test_un_modelo_se_envia_como_model_y_varios_como_la_lista_models_de_como_maximo_tres():
    uno, varios = Falso(), Falso()
    generar(uno, "m1:free")
    generar(varios, "m1:free, m2:free ,m3:free")
    assert uno.llamadas[0][2]["model"] == "m1:free" and "models" not in uno.llamadas[0][2]
    assert varios.llamadas[0][2]["models"] == ["m1:free", "m2:free", "m3:free"] and "model" not in varios.llamadas[0][2]
    with pytest.raises(ValueError):
        GeneradorOpenRouter(CLAVE_FICTICIA, "a,b,c,d", 30)                          # OpenRouter admite como máximo tres


@pytest.mark.parametrize("clave,modelo,plazo", [("", "m", 10), ("  ", "m", 10), (CLAVE_FICTICIA, "", 10), (CLAVE_FICTICIA, " , ", 10), (CLAVE_FICTICIA, "m", 0)])
def test_la_configuracion_invalida_se_rechaza(clave, modelo, plazo):
    with pytest.raises(ValueError):
        GeneradorOpenRouter(clave, modelo, plazo)


@pytest.mark.parametrize("estado", [401, 403, 404])
def test_una_clave_o_un_modelo_no_admitidos_no_son_un_fallo_transitorio(estado):
    with pytest.raises(GeneradorNoConfigurado):
        generar(Falso(estado=estado, cuerpo=b'{"error":"detalle-del-servicio-que-no-debe-salir"}'))


@pytest.mark.parametrize("estado", [400, 429, 500, 502, 503])
def test_un_servicio_limitado_o_caido_es_un_fallo_transitorio_sin_propagar_su_cuerpo(estado):
    with pytest.raises(GeneradorNoDisponible) as error:
        generar(Falso(estado=estado, cuerpo=b'{"error":"detalle-del-servicio-que-no-debe-salir"}'))
    assert "detalle-del-servicio" not in str(error.value) and CLAVE_FICTICIA not in str(error.value)


def test_el_plazo_agotado_y_los_fallos_de_conexion_tienen_su_propio_error_con_mensaje_fijo():
    with pytest.raises(TiempoAgotado) as plazo:
        generar(Falso(lanza=TimeoutError(CLAVE_FICTICIA)))
    with pytest.raises(GeneradorNoDisponible) as conexion:
        generar(Falso(lanza=ConnectionResetError(CLAVE_FICTICIA)))
    assert CLAVE_FICTICIA not in str(plazo.value) and CLAVE_FICTICIA not in str(conexion.value)


@pytest.mark.parametrize("cuerpo", [b"no es json", json.dumps({"error": {"message": "x"}}).encode(), respuesta(None), json.dumps({"choices": []}).encode(), b"x" * (generador_openrouter.MAX_RESPUESTA_BYTES + 1)])
def test_un_cuerpo_ilegible_con_error_o_sin_contenido_se_devuelve_como_nada_y_el_dominio_lo_rechaza(cuerpo):
    e = entrada()
    bruta = generar(Falso(cuerpo=cuerpo), e=e)
    assert bruta is None
    with pytest.raises(Exception):
        validar_salida(bruta, e)


def test_una_narrativa_con_campos_de_mas_o_cifras_inventadas_no_se_corrige_y_el_dominio_la_rechaza():
    e = entrada()
    extra = json.dumps({"secciones": [{"texto": "ok", "refs": ["H1"]}], "version": "99"})
    assert "campos_no_pedidos_al_modelo" in generar(Falso(cuerpo=respuesta(extra)), e=e)
    inventada = json.dumps({"secciones": [{"texto": "Persona 1 registró 7 avances.", "refs": ["H1"]}]})
    with pytest.raises(Exception):
        validar_salida(generar(Falso(cuerpo=respuesta(inventada)), e=e), e)


def test_la_clave_no_aparece_en_la_representacion_del_adaptador():
    assert CLAVE_FICTICIA not in repr(GeneradorOpenRouter(CLAVE_FICTICIA, "m1:free", 30))


def test_la_configuracion_es_explicita_solo_en_desarrollo_y_la_generacion_sigue_desactivada_por_defecto():
    base = {"informe_openrouter_api_key": CLAVE_FICTICIA, "informe_openrouter_modelo": "m1:free", "informe_openrouter_timeout_segundos": 60}
    assert get_settings().informe_habilitado is False and get_settings().informe_generador == "ninguno"
    assert Settings(informe_generador="openrouter", app_env="development", **base).informe_openrouter_modelo == "m1:free"
    for faltante in base:                                                                    # clave, modelo y plazo: ninguno tiene valor por defecto
        with pytest.raises(ValidationError):
            Settings(informe_generador="openrouter", **{k: v for k, v in base.items() if k != faltante})
    assert Settings(informe_generador="openrouter", app_env="test", **base).informe_generador == "openrouter"
    assert CLAVE_FICTICIA not in repr(Settings(informe_generador="openrouter", **base))      # la clave es un secreto de pydantic
    assert Settings(informe_generador="ninguno").informe_openrouter_api_key is None          # sin OpenRouter no se exige nada
