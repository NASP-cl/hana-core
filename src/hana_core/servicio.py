"""El protocolo que cumple todo servicio de HANA.

Un servicio es un modulo que sabe producir un dato y anunciarlo. Todos tienen la misma
forma, y esa uniformidad es lo que permite agregarlos y quitarlos sin tocar el resto:
el programador de tareas solo conoce los verbos, nunca el servicio.

Un servicio concreto hereda de ServicioBase y entrega dos cosas:
    manifiestos()  ->  que capas publica y como se dibujan
    ejecutar()     ->  el pipeline que produce los datos

Y, si recibe archivos que suben las personas (verbo `atender`):
    tipos_de_archivo      ->  que tipos de la bandeja le tocan
    procesar_archivo()    ->  que hace con cada uno

Todo lo demas (cargar y validar config, abrir el registro, anotar la corrida, los
verbos de linea de comandos) lo pone este modulo, igual para todos.
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import re
import time
import tomllib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hana_core.contrato import CONTRATO, ArchivoEstilo, Manifiesto
from hana_core.registro import LISTO, RECHAZADO, Registro, abrir_registro
from hana_core.rutas import PathManager, raiz_proyecto

logger = logging.getLogger(__name__)


@dataclass
class Resultado:
    """Lo que devuelve una corrida. Alimenta la tabla `corridas`."""

    filas: int = 0
    mensaje: str = ""
    archivos: list[str] = field(default_factory=list)


class ErrorDeContrato(Exception):
    """La configuracion o el estilo no cumplen el contrato. Lo levanta `validar`."""


class ArchivoRechazado(Exception):
    """El archivo no sirve. El mensaje es para la persona que lo subio: en sus palabras."""


#: Donde estan los archivos de la bandeja: <carpeta>/<dos primeros caracteres del id>/<id>.
VARIABLE_CARPETA = "HANA_ARCHIVOS_CARPETA"
_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def ruta_de_archivo(carpeta: Path, archivo_id: str) -> Path:
    """La ruta de un archivo de la bandeja. El id es un uuid: nunca sale una ruta de afuera."""
    if not _ID.match(archivo_id):
        raise ValueError("id de archivo invalido")
    return carpeta / archivo_id[:2] / archivo_id


class ServicioBase(ABC):
    """Base comun. No se instancia directamente."""

    #: nombre corto, igual al de la carpeta y al de `servicio.toml`
    nombre: str = ""
    #: version del contrato de capas que habla este servicio
    contrato: int = CONTRATO
    #: tipos de la bandeja `archivos` que procesa este servicio (vacio: no atiende)
    tipos_de_archivo: tuple[str, ...] = ()

    def __init__(self, raiz: Path | None = None) -> None:
        if not self.nombre:
            raise ErrorDeContrato(f"{type(self).__name__} no declara `nombre`")
        if raiz is None:
            # La raiz es la carpeta del servicio: se busca desde el archivo de la clase hija.
            raiz = raiz_proyecto(Path(inspect.getfile(type(self))).parent)
        self.rutas = PathManager(self.nombre, raiz)
        self._descriptor: dict[str, Any] | None = None
        self._config: dict[str, Any] | None = None
        self._estilos: ArchivoEstilo | None = None

    # ------------------------------------------------------------------ carga
    @property
    def descriptor(self) -> dict[str, Any]:
        """`servicio.toml`: identidad, capas que publica, agenda y secretos."""
        if self._descriptor is None:
            p = self.rutas.servicio_toml
            if not p.exists():
                raise ErrorDeContrato(f"falta {p}")
            self._descriptor = tomllib.loads(p.read_text(encoding="utf-8"))
        return self._descriptor

    @property
    def config(self) -> dict[str, Any]:
        """`config/config.json`: los parametros del proceso."""
        if self._config is None:
            p = self.rutas.config_json
            if not p.exists():
                raise ErrorDeContrato(f"falta {p}")
            self._config = json.loads(p.read_text(encoding="utf-8"))
        return self._config

    @property
    def estilos(self) -> ArchivoEstilo:
        """`config/estilo.json`: EL archivo que se edita para cambiar como se ve algo."""
        if self._estilos is None:
            p = self.rutas.estilo_json
            if not p.exists():
                raise ErrorDeContrato(f"falta {p}")
            try:
                self._estilos = ArchivoEstilo.model_validate_json(p.read_text(encoding="utf-8"))
            except Exception as e:
                raise ErrorDeContrato(f"{p}: {e}") from None
        return self._estilos

    def registro(self) -> Registro:
        return abrir_registro(self.rutas.registro_local)

    # ------------------------------------------------------- lo que cada uno pone
    @abstractmethod
    def manifiestos(self) -> list[Manifiesto]:
        """Las capas que publica este servicio, ya combinadas con su estilo."""

    @abstractmethod
    def ejecutar(self, prueba: bool = False) -> Resultado:
        """El pipeline. Con `prueba=True` no escribe nada: solo dice que haria."""

    def procesar_archivo(self, ficha: dict[str, Any], ruta: Path) -> dict[str, Any]:
        """Procesa un archivo de la bandeja y devuelve lo que salio (va a `resultado`).

        `ficha` es su fila en la bandeja (tipo, nombre, quien lo subio, datos); `ruta`, el
        archivo en disco. Si no sirve, levanta ArchivoRechazado con el motivo.
        """
        raise NotImplementedError(f"{self.nombre} no procesa archivos")

    # ------------------------------------------------------------------ verbos
    def validar(self) -> list[str]:
        """Revisa contrato, descriptor, config, estilo y secretos. No escribe nada.

        Devuelve la lista de problemas: vacia significa que esta todo bien.
        """
        problemas: list[str] = []

        if self.contrato != CONTRATO:
            problemas.append(f"el servicio habla contrato {self.contrato} y core {CONTRATO}")

        try:
            d = self.descriptor
            if d["servicio"]["nombre"] != self.nombre:
                problemas.append(
                    f"servicio.toml dice {d['servicio']['nombre']!r} y la clase {self.nombre!r}"
                )
            declaradas = set(d.get("publica", {}).get("capas", []))
        except (ErrorDeContrato, KeyError) as e:
            problemas.append(str(e))
            declaradas = set()

        try:
            self.config
        except ErrorDeContrato as e:
            problemas.append(str(e))

        try:
            self.estilos
        except ErrorDeContrato as e:
            problemas.append(str(e))

        if not problemas:
            try:
                ms = self.manifiestos()
            except Exception as e:
                problemas.append(f"no se pudieron armar los manifiestos: {e}")
                ms = []
            publicadas = {m.capa for m in ms}
            if declaradas and publicadas != declaradas:
                sobran = sorted(publicadas - declaradas)
                faltan = sorted(declaradas - publicadas)
                if sobran:
                    problemas.append(f"capas que no declara servicio.toml: {sobran}")
                if faltan:
                    problemas.append(f"capas declaradas que nadie publica: {faltan}")

        from hana_core.secretos import faltantes

        requeridos = self.descriptor.get("secretos", {}).get("requiere", []) if not problemas else []
        sin_definir = faltantes(requeridos)
        if sin_definir:
            # No es un error: sin credenciales el servicio corre contra el registro local.
            logger.warning(f"secretos sin definir (se usara el registro local): {sin_definir}")

        return problemas

    def registrar(self) -> int:
        """Publica el manifiesto en el registro. Idempotente."""
        ms = self.manifiestos()
        n = self.registro().publicar(ms)
        logger.info(f"registradas {n} capas: {', '.join(m.capa for m in ms)}")
        return n

    def correr(self, prueba: bool = False) -> Resultado:
        """Ejecuta el pipeline y anota la corrida."""
        from hana_core.corridas import anotar

        with anotar(self.registro(), self.nombre, prueba) as corrida:
            res = self.ejecutar(prueba=prueba)
            corrida.filas = res.filas
            corrida.mensaje = res.mensaje
        return res

    def atender_una_vez(self, registro: Registro | None = None) -> int:
        """Procesa lo que haya en la bandeja para este servicio. Devuelve cuantos resolvio."""
        if not self.tipos_de_archivo:
            return 0
        reg = registro or self.registro()
        carpeta = os.environ.get(VARIABLE_CARPETA, "")
        resueltos = 0
        for ficha in reg.pendientes(self.nombre, list(self.tipos_de_archivo)):
            archivo_id = str(ficha.get("archivo_id", ""))
            try:
                if not carpeta:
                    raise ArchivoRechazado("El servidor no tiene configurada la carpeta de archivos.")
                ruta = ruta_de_archivo(Path(carpeta), archivo_id)
                if not ruta.is_file():
                    raise ArchivoRechazado("El archivo no llegó al servidor. Vuelva a subirlo.")
                resultado = self.procesar_archivo(ficha, ruta)
                reg.resolver(archivo_id, LISTO, resultado=resultado)
                logger.info(f"archivo {archivo_id} ({ficha.get('tipo')}) listo: {resultado}")
            except ArchivoRechazado as e:
                reg.resolver(archivo_id, RECHAZADO, motivo=str(e))
                logger.info(f"archivo {archivo_id} rechazado: {e}")
            except Exception as e:
                # Un error nuestro no se le muestra a la persona con detalles internos.
                reg.resolver(archivo_id, RECHAZADO, motivo="No se pudo procesar el archivo. Avise al equipo.")
                logger.error(f"archivo {archivo_id}: {type(e).__name__}: {e}")
                logger.debug("detalle", exc_info=True)
            resueltos += 1
        return resueltos

    def atender(self, intervalo: float = 10, una_vez: bool = False) -> int:
        """Revisa la bandeja cada `intervalo` segundos y procesa lo que llega.

        Queda encendido (lo levanta systemd y lo reinicia si cae). Una caida de la red o
        de la base no lo detiene: lo anota y vuelve a intentar en la vuelta siguiente.
        """
        if not self.tipos_de_archivo:
            raise ErrorDeContrato(f"{self.nombre} no declara `tipos_de_archivo`: no atiende archivos")
        logger.info(f"atendiendo {', '.join(self.tipos_de_archivo)} cada {intervalo:g} s")
        total = 0
        reg = self.registro()
        while True:
            try:
                n = self.atender_una_vez(reg)
            except Exception as e:
                logger.error(f"no se pudo revisar la bandeja: {e}")
                n = 0
            if n:
                from hana_core.corridas import anotar

                with anotar(reg, self.nombre) as corrida:
                    corrida.filas = n
                    corrida.mensaje = f"{n} archivo(s) atendido(s)"
            total += n
            if una_vez:
                return total
            time.sleep(intervalo)

    def estado(self) -> dict[str, Any]:
        """Ultima corrida y capas publicadas. No escribe nada."""
        reg = self.registro()
        return {
            "servicio": self.nombre,
            "contrato": self.contrato,
            "capas": [f["capa_id"] for f in reg.listar(self.nombre)],
            "ultima_corrida": reg.ultima_corrida(self.nombre),
        }
