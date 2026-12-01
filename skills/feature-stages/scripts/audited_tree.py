#!/usr/bin/env python3
"""Qué cuenta como árbol auditado y qué es registro o herramienta.

Una sola política, leída por `snapshot.py` y por `diff_scope.py`. Cuando cada
script llevaba su propia lista, la exclusión de un lado no alcanzaba al otro:
el diff absolvía una ruta que el snapshot hedía, o al revés, y la etapa quedaba
con un `tree=` que no hablaba del mismo árbol que su alcance (B-52).

Se reconoce por **forma**, nunca por el nombre de una etapa ni de un archivo de
un consumidor:

- **Errores de guardado de macOS** (`.DS_Store`, `._*`): los escribe Finder con
  doble clic en una carpeta. No son código y no los versiona git.
- **Herramientas del agente que viajan con el repositorio** (`.agents/`) y el
  lockfile `skills-lock.json`: las skills viven dentro del repositorio del
  consumidor y actualizarlas toca solo esas rutas. Sin excluirlas, cada
  `npx skills update` abre una docena de `ERROR` B-27 por rutas que no son
  código del producto, y movería el `tree=` de la pasada que acaba de medir.
  `.claude/` y `.cursor/` **no** se excluyen: son configuración de desarrollo
  del proyecto y un archivo de ahí puede ser el cambio que se audita.
- **Registro del ciclo**: `.yerro/` (incluido `approvals.yml`) y, dentro de
  una carpeta de etapa, sus documentos (`CONCILIACION.md`, `TAREAS.md`,
  `AUDIT.md`, `README.md` y los `TAREAS-delta-NN.md`). Un archivo de código
  dentro de la carpeta de etapa sí cuenta. La forma del nombre de carpeta no
  alcanza para reconocer una etapa —un `lib/01-export/` de una librería no es
  un panel—, así que la carpeta debe contener un artefacto de etapa
  (`CONCILIACION.md`, `TAREAS.md` o `AUDIT.md`); sin él, sus documentos son
  código como cualquier otro y `README.md` deja de ser un nombre mágico.
- **El índice del panel** (`README.md` en la raíz del panel): su fila de
  estado se escribe al cerrar y el snapshot ya lo excluye porque es la raíz de
  un panel (B-49). Sin esta regla el cruce de alcance lo reclamaba como
  alcance nuevo y el cierre de una etapa no podía terminar: crear el índice y
  escribir la fila que lo cierra son el mismo acto. Se reconoce por la
  vecindad —la carpeta contiene carpetas de etapa de verdad, con artefacto—,
  no por su nombre: un `README.md` de librería sigue contando, incluso dentro
  de un `lib/01-export/` cuyo padre tiene carpetas numeradas.
- **Secretos locales sin versionar** (`.env`, `.env.*`, `*.local`): nunca se
  versionan y declararlos en una tarea empujaría a escribir la credencial en
  el árbol de la etapa (B-46). Un `.env.example` es contrato y sí cuenta.
- **Bytecode de Python** (`__pycache__/`, `*.pyc`, `*.pyo`): lo escribe el
  intérprete al importar; contarlo haría que correr el validador invalidara
  la pasada que acaba de medir.

La política es la de **una ruta relativa a la raíz del repositorio**: la
misma pregunta, la misma respuesta, en el snapshot y en el diff. Los paneles
de etapa y las exclusiones que el usuario pasa a `snapshot.py` siguen siendo
carpetas enteras resueltas por `snapshot.py`; este módulo no las conoce.

Solo stdlib. No consume tokens.
"""
from __future__ import annotations

import re
from pathlib import Path

# Herramientas que viajan con el repositorio y no son código del producto.
TOOLING_PREFIXES = (".agents/",)
TOOLING_NAMES = ("skills-lock.json",)
# Registro del ciclo: no es el árbol auditado.
REGISTRY_PREFIXES = (".yerro/",)
# Nombres de los documentos de una etapa (`NN-nombre`).
STAGE_DOCUMENTS = ("CONCILIACION.md", "TAREAS.md", "AUDIT.md", "README.md")
# Un artefacto de etapa es lo que la hace etapa: sin uno, `NN-nombre` es
# solo una carpeta numerada.
STAGE_ARTIFACTS = ("CONCILIACION.md", "TAREAS.md", "AUDIT.md")
STAGE_DELTA_RE = re.compile(r"^TAREAS-delta-\d{2,}\.md$")


def normalize(path: str) -> str:
    """Ruta comparable: sin `./` inicial, separadores POSIX.

    `lstrip("./")` borraría caracteres, no el prefijo: `.yerro/x` quedaría
    `yerro/x` y dejaría de coincidir con `.yerro/`. Por eso `removeprefix`.
    """
    value = path.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def parts_of(path: str) -> list[str]:
    return [part for part in normalize(path).split("/") if part and part != "."]


def is_bytecode(path: str) -> bool:
    """Un `__pycache__` o un `*.pyc`/`*.pyo` es ejecución, no código auditado."""
    parts = parts_of(path)
    name = parts[-1] if parts else normalize(path)
    return "__pycache__" in parts or name.endswith((".pyc", ".pyo"))


def is_local_secret(path: str) -> bool:
    """Credencial local sin versionar: no es código que se audite (B-46)."""
    name = path.rsplit("/", 1)[-1]
    if name == ".env.example" or name.endswith(".example"):
        return False
    return name == ".env" or name.startswith(".env.") or name.endswith(".local")


def is_save_junk(path: str) -> bool:
    """`.DS_Store` y `._*`: los escribe Finder al abrir una carpeta."""
    name = path.rsplit("/", 1)[-1]
    return name == ".DS_Store" or name.startswith("._")


def is_tooling(path: str) -> bool:
    """Herramientas del agente que viajan con el repositorio (B-52)."""
    value = normalize(path)
    return value.startswith(TOOLING_PREFIXES) or value.rsplit("/", 1)[-1] in TOOLING_NAMES


def is_stage_folder(folder: Path) -> bool:
    """¿La carpeta es una etapa de verdad, no solo una vecina con nombre `NN-x`?

    Se reconoce por tener un artefacto de etapa. Sin la guarda, un
    `lib/01-export/README.md` de una librería se tomaba por registro y su
    cambio dejaba de romper la identidad.
    """
    return folder.is_dir() and any((folder / name).is_file() for name in STAGE_ARTIFACTS)


def is_panel_index(folder: Path) -> bool:
    """¿La carpeta es un panel: tiene etapas de verdad debajo?

    Se mira la propia carpeta, no el padre: un `lib/01-export/README.md`
    cuelga de `lib/`, que a su vez contiene una carpeta con forma `NN-x`,
    y mirar el padre absolvía ese README de librería. La etapa exige
    artefacto (`is_stage_folder`), no solo el nombre: si no, cualquier
    vecina numerada convertía su carpeta en panel.
    """
    if not folder.is_dir():
        return False
    return any(is_stage_folder(child) for child in folder.iterdir())


def is_registry(path: str, root: Path | None = None) -> bool:
    """`.yerro/` completo, los documentos de una etapa y el índice del panel.

    `root` permite comprobar la vecindad: que la carpeta es una etapa (tiene
    artefacto) o que el `README.md` es el índice de un panel. Sin `root` —o
    con una ruta que no existe en disco— se decide por nombre, que es lo que
    usan las rutas que git nombra pero no ha materializado.
    """
    value = normalize(path)
    if value.startswith(REGISTRY_PREFIXES):
        return True
    parts = parts_of(value)
    if not parts:
        return False
    name = parts[-1]
    folder = root.joinpath(*parts[:-1]) if root is not None else None
    # El índice del panel: lo escribe el cierre y el snapshot ya lo excluye
    # por ser la raíz de un panel (B-49). Sin esto, crear el índice y escribir
    # la fila de la etapa eran alcance nuevo, y la etapa no podía cerrar.
    if name == "README.md":
        return folder is not None and is_panel_index(folder)
    if len(parts) < 2:
        return False
    if name not in STAGE_DOCUMENTS and not STAGE_DELTA_RE.match(name):
        return False
    if root is None:
        return True
    if not folder.is_dir():
        # La ruta no está materializada: se decide por nombre, como antes. Una
        # etapa recién borrada deja de contar como registro, no como código.
        return True
    return is_stage_folder(folder)


def is_excluded(path: str, root: Path | None = None) -> bool:
    """¿La ruta está fuera del árbol auditado por su forma?

    Es la pregunta única: `touched_files` la usa para no reclamar la ruta como
    alcance nuevo y `snapshot.py` para sacarla del `tree=`. `root` solo hace
    falta para confirmar que la carpeta de la ruta es una etapa.
    """
    return (
        is_save_junk(path)
        or is_tooling(path)
        or is_registry(path, root)
        or is_bytecode(path)
        or is_local_secret(path)
    )