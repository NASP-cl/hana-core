"""El registro: la tabla `capas`, la bitacora `corridas` y la bandeja `archivos`.

Los servicios escriben aqui su manifiesto; la web lee de aqui y dibuja. Es la bisagra
entre ambos lados y la razon por la que agregar un servicio no toca el visualizador.

La bandeja `archivos` guarda la ficha de cada archivo que una persona subio para que lo
procese un servicio (el archivo mismo esta en disco, ver `ServicioBase.atender`). El
servicio lee las fichas pendientes y las resuelve: lista o rechazada, con su motivo.

Hay dos implementaciones con la misma interfaz:
  - RegistroSupabase: produccion. Necesita HANA_SUPABASE_SECRET_KEY y HANA_SUPABASE_URL.
  - RegistroLocal:    escribe JSON en datos/registro/. Permite correr los verbos
                      sin credenciales, que es como se trabaja antes de tener proyecto.

`abrir_registro()` elige segun lo que haya en el entorno y lo dice en el log.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hana_core.contrato import Manifiesto
from hana_core.secretos import secreto_opcional

logger = logging.getLogger(__name__)

AGENTE = "hana-core/0.2"

#: Los estados de una ficha de la bandeja.
PENDIENTE, LISTO, RECHAZADO = "Pendiente", "Listo", "Rechazado"


def ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Registro(ABC):
    """Lo que todo registro sabe hacer."""

    @abstractmethod
    def publicar(self, manifiestos: list[Manifiesto]) -> int: ...

    @abstractmethod
    def listar(self, servicio: str | None = None) -> list[dict[str, Any]]: ...

    @abstractmethod
    def anotar_corrida(self, fila: dict[str, Any]) -> None: ...

    @abstractmethod
    def ultima_corrida(self, servicio: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def pendientes(self, servicio: str, tipos: list[str], limite: int = 20) -> list[dict[str, Any]]:
        """Las fichas de la bandeja que esperan a este servicio, de la mas antigua a la nueva."""

    @abstractmethod
    def resolver(self, archivo_id: str, estado: str, motivo: str = "", resultado: dict[str, Any] | None = None) -> None:
        """Deja una ficha lista o rechazada, con su motivo y lo que salio de procesarla."""


class RegistroLocal(Registro):
    """Registro en disco. Mismo contrato, sin credenciales."""

    def __init__(self, carpeta: Path) -> None:
        self.carpeta = carpeta
        self.carpeta.mkdir(parents=True, exist_ok=True)
        self.capas = carpeta / "capas.json"
        self.corridas = carpeta / "corridas.json"
        self.archivos = carpeta / "archivos.json"

    def _leer(self, p: Path) -> list[dict[str, Any]]:
        if not p.exists():
            return []
        return json.loads(p.read_text(encoding="utf-8"))

    def _escribir(self, p: Path, filas: list[dict[str, Any]]) -> None:
        p.write_text(json.dumps(filas, ensure_ascii=False, indent=2), encoding="utf-8")

    def publicar(self, manifiestos: list[Manifiesto]) -> int:
        filas = {f["capa_id"]: f for f in self._leer(self.capas)}
        for m in manifiestos:
            f = m.fila()
            f["actualizado"] = ahora()
            filas[f["capa_id"]] = f
        self._escribir(self.capas, sorted(filas.values(), key=lambda f: f["capa_id"]))
        logger.info(f"registro local: {len(manifiestos)} manifiestos en {self.capas}")
        return len(manifiestos)

    def listar(self, servicio: str | None = None) -> list[dict[str, Any]]:
        filas = self._leer(self.capas)
        return [f for f in filas if servicio is None or f["servicio"] == servicio]

    def anotar_corrida(self, fila: dict[str, Any]) -> None:
        filas = self._leer(self.corridas)
        filas.append(fila)
        self._escribir(self.corridas, filas[-200:])

    def ultima_corrida(self, servicio: str) -> dict[str, Any] | None:
        filas = [f for f in self._leer(self.corridas) if f.get("servicio") == servicio]
        return filas[-1] if filas else None

    def pendientes(self, servicio: str, tipos: list[str], limite: int = 20) -> list[dict[str, Any]]:
        filas = [
            f for f in self._leer(self.archivos)
            if f.get("servicio") == servicio and f.get("tipo") in tipos and f.get("estado") == PENDIENTE
        ]
        return sorted(filas, key=lambda f: f.get("subido_el", ""))[:limite]

    def resolver(self, archivo_id: str, estado: str, motivo: str = "", resultado: dict[str, Any] | None = None) -> None:
        filas = self._leer(self.archivos)
        for f in filas:
            if f.get("archivo_id") == archivo_id:
                f.update(estado=estado, motivo=motivo, resultado=resultado or {}, procesado_el=ahora())
        self._escribir(self.archivos, filas)


class RegistroSupabase(Registro):
    """Registro sobre PostgREST. Escribe con la secret key, que nunca llega al navegador."""

    def __init__(self, url: str, llave: str) -> None:
        self.url = url.rstrip("/")
        self._llave = llave

    def _pide(self, metodo: str, ruta: str, cuerpo: Any = None, extra: dict | None = None) -> Any:
        cabeceras = {
            "apikey": self._llave,
            "Authorization": f"Bearer {self._llave}",
            "Content-Type": "application/json",
            "User-Agent": AGENTE,
            **(extra or {}),
        }
        datos = None if cuerpo is None else json.dumps(cuerpo).encode()
        req = urllib.request.Request(f"{self.url}{ruta}", data=datos, headers=cabeceras, method=metodo)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                txt = r.read().decode()
                return json.loads(txt) if txt else None
        except urllib.error.HTTPError as e:
            # Nunca se imprime la llave, solo lo que respondio el servidor.
            raise RuntimeError(f"{metodo} {ruta} -> {e.code}: {e.read().decode()[:300]}") from None

    def publicar(self, manifiestos: list[Manifiesto]) -> int:
        filas = []
        for m in manifiestos:
            f = m.fila()
            f["actualizado"] = ahora()
            filas.append(f)
        self._pide(
            "POST",
            "/rest/v1/capas?on_conflict=capa_id",
            filas,
            {"Prefer": "resolution=merge-duplicates,return=minimal"},
        )
        logger.info(f"registro: {len(filas)} manifiestos publicados en capas")
        return len(filas)

    def listar(self, servicio: str | None = None) -> list[dict[str, Any]]:
        q = "/rest/v1/capas?select=capa_id,servicio,capa,tipo,ui,actualizado&order=capa_id"
        if servicio:
            q += f"&servicio=eq.{servicio}"
        return self._pide("GET", q) or []

    def anotar_corrida(self, fila: dict[str, Any]) -> None:
        self._pide("POST", "/rest/v1/corridas", [fila], {"Prefer": "return=minimal"})

    def ultima_corrida(self, servicio: str) -> dict[str, Any] | None:
        filas = self._pide(
            "GET",
            f"/rest/v1/corridas?servicio=eq.{servicio}&order=inicio.desc&limit=1",
        )
        return filas[0] if filas else None

    def pendientes(self, servicio: str, tipos: list[str], limite: int = 20) -> list[dict[str, Any]]:
        if not tipos:
            return []
        en = ",".join(urllib.parse.quote(t, safe="") for t in tipos)
        q = (
            f"/rest/v1/archivos?servicio=eq.{urllib.parse.quote(servicio, safe='')}&tipo=in.({en})"
            f"&estado=eq.{PENDIENTE}&order=subido_el&limit={int(limite)}"
        )
        return self._pide("GET", q) or []

    def resolver(self, archivo_id: str, estado: str, motivo: str = "", resultado: dict[str, Any] | None = None) -> None:
        self._pide(
            "PATCH",
            f"/rest/v1/archivos?archivo_id=eq.{urllib.parse.quote(archivo_id, safe='')}",
            {"estado": estado, "motivo": motivo[:500], "resultado": resultado or {}, "procesado_el": ahora()},
            {"Prefer": "return=minimal"},
        )


def abrir_registro(carpeta_local: Path) -> Registro:
    """Supabase si el entorno lo permite; si no, el registro local."""
    url = secreto_opcional("HANA_SUPABASE_URL")
    llave = secreto_opcional("HANA_SUPABASE_SECRET_KEY")
    if url and llave and "PENDIENTE" not in url:
        logger.info(f"registro: Supabase ({url})")
        return RegistroSupabase(url, llave)
    logger.info(f"registro: local en {carpeta_local} (sin credenciales de Supabase)")
    return RegistroLocal(carpeta_local)
