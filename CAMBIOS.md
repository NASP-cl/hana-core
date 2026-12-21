# Cambios

## v0.2.0 · 2026-12-22

Agrega; no cambia nada de lo anterior. El contrato de capas sigue en 1.

- Verbo `atender`: procesa los archivos que suben las personas. Queda encendido y revisa
  la bandeja cada `--intervalo` segundos (10 por defecto); `--una-vez` revisa y termina.
- `ServicioBase.tipos_de_archivo` y `procesar_archivo(ficha, ruta)`: lo que pone cada
  servicio que recibe archivos. `ArchivoRechazado(motivo)` rechaza un archivo con un
  mensaje para quien lo subió; cualquier otro error se rechaza sin mostrar el detalle.
- La bandeja es la tabla `archivos` del registro (`Registro.pendientes` y
  `Registro.resolver`). Los archivos están en disco, en `HANA_ARCHIVOS_CARPETA`, como
  `<dos primeros caracteres del id>/<id>`.
- Cuando atiende algo, lo anota en `corridas`.

## v0.1.0 · 2026-10-27

Primera versión publicada.

- Contrato de capas 1: manifiesto, fuente, estilos continuo y por clases, archivo de estilo.
- `ServicioBase` y los cuatro verbos: `validar`, `registrar`, `correr`, `estado`.
- Registro en Supabase, o en archivos locales cuando no hay credenciales, y bitácora de corridas.
- `PathManager`: la raíz de un servicio es la carpeta que tiene su `servicio.toml`. `HANA_DATOS` lleva `datos/` y `outputs/` a otro disco.
- `hana_core.arquitectura`: la revisión automática de las reglas de un servicio (`python -m hana_core.arquitectura`).
