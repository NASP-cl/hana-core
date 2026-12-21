"""Pruebas del verbo `atender`: la bandeja de archivos que suben las personas.

Usa el registro local (JSON en disco) y un servicio minimo que cuenta las lineas de un
archivo de texto. Nada de esto depende de la red.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from hana_core import ArchivoRechazado, Resultado, ServicioBase
from hana_core.registro import RegistroLocal
from hana_core.servicio import ErrorDeContrato, ruta_de_archivo


class Lineas(ServicioBase):
    nombre = "lineas"
    tipos_de_archivo = ("texto",)

    def manifiestos(self) -> list:
        return []

    def ejecutar(self, prueba: bool = False) -> Resultado:
        return Resultado()

    def procesar_archivo(self, ficha: dict[str, Any], ruta: Path) -> dict[str, Any]:
        texto = ruta.read_text(encoding="utf-8")
        if not texto.strip():
            raise ArchivoRechazado("El archivo está vacío.")
        if texto.startswith("falla"):
            raise RuntimeError("detalle interno que no debe ver la persona")
        return {"lineas": len(texto.splitlines())}


@pytest.fixture
def entorno(tmp_path: Path, monkeypatch):
    carpeta = tmp_path / "archivos"
    monkeypatch.setenv("HANA_ARCHIVOS_CARPETA", str(carpeta))
    registro = RegistroLocal(tmp_path / "registro")
    servicio = Lineas(raiz=tmp_path)

    def subir(contenido: str | None, tipo: str = "texto", servicio_de: str = "lineas") -> str:
        archivo_id = str(uuid.uuid4())
        if contenido is not None:
            ruta = ruta_de_archivo(carpeta, archivo_id)
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_text(contenido, encoding="utf-8")
        filas = json.loads(registro.archivos.read_text(encoding="utf-8")) if registro.archivos.exists() else []
        filas.append({
            "archivo_id": archivo_id, "servicio": servicio_de, "tipo": tipo, "nombre": "a.txt",
            "estado": "Pendiente", "subido_el": f"2026-12-21T10:00:{len(filas):02d}+00:00",
        })
        registro.archivos.write_text(json.dumps(filas), encoding="utf-8")
        return archivo_id

    def ficha(archivo_id: str) -> dict[str, Any]:
        filas = json.loads(registro.archivos.read_text(encoding="utf-8"))
        return next(f for f in filas if f["archivo_id"] == archivo_id)

    return servicio, registro, subir, ficha


def test_procesa_lo_suyo_y_deja_cada_ficha_resuelta(entorno):
    servicio, registro, subir, ficha = entorno
    bueno = subir("uno\ndos\ntres\n")
    vacio = subir("   ")
    roto = subir("falla aqui")
    sin_archivo = subir(None)
    ajeno = subir("de otro servicio", servicio_de="otro")
    otro_tipo = subir("otro tipo", tipo="imagen")

    assert servicio.atender_una_vez(registro) == 4
    assert ficha(bueno)["estado"] == "Listo"
    assert ficha(bueno)["resultado"] == {"lineas": 3}
    assert ficha(vacio)["estado"] == "Rechazado"
    assert ficha(vacio)["motivo"] == "El archivo está vacío."
    # Un error del servicio se rechaza sin mostrar el detalle interno.
    assert ficha(roto)["estado"] == "Rechazado"
    assert "detalle interno" not in ficha(roto)["motivo"]
    assert ficha(sin_archivo)["motivo"].startswith("El archivo no llegó")
    # Lo que no le toca queda esperando a quien le toca.
    assert ficha(ajeno)["estado"] == "Pendiente"
    assert ficha(otro_tipo)["estado"] == "Pendiente"
    # Lo ya resuelto no se vuelve a procesar.
    assert servicio.atender_una_vez(registro) == 0


def test_atender_una_vez_anota_la_corrida(entorno, monkeypatch):
    servicio, registro, subir, _ = entorno
    monkeypatch.setattr(servicio, "registro", lambda: registro)
    subir("hola\n")
    assert servicio.atender(una_vez=True) == 1
    assert registro.ultima_corrida("lineas")["filas"] == 1


def test_sin_carpeta_configurada_se_rechaza_con_un_motivo(entorno, monkeypatch):
    servicio, registro, subir, ficha = entorno
    archivo_id = subir("hola\n")
    monkeypatch.delenv("HANA_ARCHIVOS_CARPETA")
    servicio.atender_una_vez(registro)
    assert ficha(archivo_id)["motivo"] == "El servidor no tiene configurada la carpeta de archivos."


def test_un_servicio_sin_tipos_no_atiende(tmp_path: Path):
    class Nada(Lineas):
        nombre = "nada"
        tipos_de_archivo = ()

    with pytest.raises(ErrorDeContrato):
        Nada(raiz=tmp_path).atender(una_vez=True)


@pytest.mark.parametrize("malo", ["../../etc/passwd", "abc", "", "00000000-0000-0000-0000-00000000000Z"])
def test_la_ruta_sale_solo_de_un_uuid(tmp_path: Path, malo: str):
    with pytest.raises(ValueError):
        ruta_de_archivo(tmp_path, malo)
