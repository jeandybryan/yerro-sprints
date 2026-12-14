#!/usr/bin/env python3
"""Identidad reproducible del código que se está auditando.

Uso: snapshot.py <path> [--exclude PATH]... [--json]

Calcula, sin tocar el índice real de git, una identidad content-addressable
del árbol de trabajo: el commit de HEAD, el árbol que resultaría de incluir el
estado actual y si hay cambios sin commitear. Es la misma identidad que una
pasada de `AUDIT.md` registra en `**Snapshot:**`.

`--exclude PATH` saca una ruta (archivo o carpeta, relativa a la raíz del repo)
del cálculo. Se usa para excluir el árbol de la feature: la evidencia puede
cambiar mientras se escribe el veredicto, y el snapshot debe identificar el
código, no el archivo que lo describe. Sin exclusiones, cualquier escritura en
`AUDIT.md` invalidaría su propia evidencia.

B-49: el índice del panel (`README.md` junto a las carpetas de etapa) se excluye por
forma, sin nombrar etapas: su fila de estado se escribe justo al cerrar la
etapa que documenta, y mantenerla dentro obliga a una pasada nueva para
cambiar una celda. Lo que se audita es el árbol de la etapa; el índice se
juzga por su contenido (estado y veredicto de la fila), no por identidad.

S61: se excluyen **todas** las carpetas de etapa del panel, no solo la
auditada. Si el snapshot de una etapa incluyera los documentos de las demás,
escribirlos en la vecina cambiaría el árbol auditado y obligaría a repetir la
pasada sin un cambio de código. Un archivo del panel que no es de etapa —un
fichero compartido, código— sigue contando.

B-52: el árbol auditado es **el código del producto**. `audited_tree.py` es la
política única —la misma que `diff_scope.py`— y saca por forma, sin que nadie
tenga que pasarlas: las herramientas del agente que viajan con el repositorio
(`.agents/` y `skills-lock.json`), `.yerro/` y los documentos de etapa, los
secretos locales, el ruido de Finder (`.DS_Store`, `._*`) y el bytecode de
Python (`__pycache__/`, `*.pyc` / `*.pyo`). Las dos últimas razones son las
mismas de antes: las skills viven dentro del repositorio que se audita, y si
ese repositorio no ignora `__pycache__` —un consumidor que no es un proyecto
Python no lo tiene en `.gitignore`— correr el validador cambiaría el `tree=`
de la pasada que acaba de medir. Con `.agents/` dentro, cada `npx skills
update` movía el árbol sin cambiar una línea de producto. Se saca por forma,
esté o no versionado. Estas rutas no se escriben en `exclude=`: son la
política del paquete, no una exclusión de este repositorio.

Salida canónica, apta para pegar después de `**Snapshot:**`:

    head=<sha> tree=<sha> dirty=<si|no> exclude=<ninguno|a,b>

`tree=` es la identidad del código auditado; `head=` es el commit desde el que
se partió. Un commit que solo toca rutas excluidas mueve `head` y deja `tree=`
igual: el árbol auditado no cambió, y la pasada sigue siendo válida.

Salida: 0 si calcula la identidad; 2 si la ruta no está en un repositorio git.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# B-52: la política de qué no se audita vive en `audited_tree.py`, la misma
# que usa `diff_scope.py`. Duplicarla aquí fue lo que dejó al diff
# absolviendo rutas que el snapshot seguía contando en el `tree=`.
from audited_tree import is_bytecode as _is_bytecode, is_excluded as _is_excluded, normalize as _normalize_path, panel_roots as _panel_roots # noqa: E402

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# Una carpeta de etapa dentro del panel: `07-agente-chat`, `01-export`.
STAGE_DIR_RE = re.compile(r"^\d{2,}-[a-z0-9][a-z0-9-]*$", re.I)


class SnapshotError(Exception):
    """No se puede calcular una identidad reproducible."""


def _run(root: Path, args: list[str], *, env: dict[str, str] | None = None, stdin: str | None = None):
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
        input=stdin,
        check=False,
    )


def repo_root(path: Path) -> Path:
    result = _run(path, ["rev-parse", "--show-toplevel"])
    if result.returncode != 0 or not result.stdout.strip():
        raise SnapshotError(f"{path} no está dentro de un repositorio git")
    return Path(result.stdout.strip()).resolve()


def _relative(root: Path, path: Path) -> str:
    """Ruta relativa a la raíz del repo; las relativas se interpretan desde ahí."""
    candidate = path if path.is_absolute() else root / path
    try:
        resolved = candidate.resolve()
    except OSError as error:
        raise SnapshotError(f"no se puede resolver {path}: {error}") from error
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError as error:
        raise SnapshotError(f"{path} queda fuera del repositorio {root}") from error


def panel_of(path: Path) -> Path | None:
    """Carpeta del panel al que pertenece una etapa, si la hay.

    El panel es la carpeta que tiene, como hermanas, carpetas de etapa
    (`NN-nombre`). Se reconoce por la forma del nombre y por la vecindad, nunca
    por una ruta de un consumidor: el paquete no conoce sus etapas. Solo se
    mira la propia carpeta y su padre, para no confundir cualquier carpeta con
    subcarpetas `NN-nombre` con un panel.
    """
    start = path.resolve()
    directory = start if start.is_dir() else start.parent
    for candidate in (directory, directory.parent):
        if not candidate.is_dir():
            continue
        siblings = [
            child
            for child in candidate.iterdir()
            if child.is_dir() and STAGE_DIR_RE.match(child.name)
        ]
        if siblings:
            return candidate
    return None


def documentation(path: Path, excludes: tuple[Path, ...]) -> set[Path]:
    """Los documentos que no se auditan, aunque vivan en el mismo panel.

    Todas las carpetas de etapa del panel —y su índice— son registro, no
    código. Si el snapshot de una etapa incluyera los documentos de las
    demás, escribir en la etapa vecina cambiaría el árbol auditado y
    obligaría a repetir una pasada sin un cambio de código: fue lo que dejó
    las pasadas 7 y 8 de las etapas 07 y 08 con un `tree=` que ningún commit
    reproducía. Se excluye por forma y **solo** las carpetas `NN-nombre` y el
    índice: un archivo que no es de etapa dentro del panel sigue contando.
    """
    found: set[Path] = set()
    panels: set[Path] = set()
    for item in (path, *excludes):
        absolute = item if item.is_absolute() else Path.cwd() / item
        panel = panel_of(absolute)
        if panel is not None:
            panels.add(panel)
    for panel in panels:
        if (panel / "README.md").is_file():
            found.add(panel / "README.md")
        found.update(
            child
            for child in panel.iterdir()
            if child.is_dir() and STAGE_DIR_RE.match(child.name)
        )
    return found


def foreign_panels(root: Path, path: Path, excludes: tuple[Path, ...]) -> tuple[str, ...]:
    """Paneles ajenos al auditado, como rutas relativas a la raíz del repo.

    El árbol de una etapa no incluye los documentos ni el código de los
    paneles vecinos. Se resuelven por forma (`audited_tree.panel_roots`) y se
    sacan por política, no con `--exclude`: no son una exclusión de este
    repositorio y grabarlas en `exclude=` haría crecer la identidad con cada
    panel nuevo.
    """
    own: set[Path] = set()
    for item in (path, *excludes):
        absolute = item if item.is_absolute() else root / item
        panel = panel_of(absolute)
        if panel is not None:
            own.add(panel.resolve())
    foreign = _panel_roots(root) - own
    return tuple(sorted(_relative(root, item) for item in foreign))


def _cached_paths(root: Path, env: dict[str, str]) -> list[str]:
    listed = _run(root, ["ls-files", "--cached", "-z"], env=env)
    if listed.returncode != 0:
        raise SnapshotError(f"git ls-files falló: {listed.stderr.strip()}")
    return [item for item in listed.stdout.split("\0") if item]


def _force_remove(root: Path, env: dict[str, str], paths: list[str]) -> None:
    if not paths:
        return
    removed = _run(
        root,
        ["update-index", "--force-remove", "-z", "--stdin"],
        env=env,
        stdin="\0".join(paths) + "\0",
    )
    if removed.returncode != 0:
        raise SnapshotError(f"git update-index falló: {removed.stderr.strip()}")


def identity(path: Path, excludes: tuple[Path, ...] = ()) -> str:
    """Identidad canónica del árbol de trabajo en `path`.

    La identidad es **el `tree=`**, y solo él. Se graban además `head=`,
    `dirty=` y `exclude=` como información de cómo se partió y se calculó,
    pero ninguno entra en la comparación: el `head=` describe el commit desde
    el que se empezó, no lo que se auditó —quien commitea la documentación de
    la etapa, que está excluida, o el índice del panel lo mueve sin cambiar
    una línea de código—; `exclude=` es la lista con la que se calculó y
    crece al dar de alta otra etapa sin tocar el contenido; y `dirty=` es un
    derivado del propio árbol, que ya es content-addressable (B-53). Se graba
    igual para saber de dónde se partió, y el validador no lo compara.
    """
    if not path.exists():
        raise SnapshotError(f"{path} no existe")
    root = repo_root(path)
    # B-49: el índice del panel de una etapa se excluye con ella. El cierre
    # toma el snapshot desde la raíz del repo con `--exclude <etapa>`; tomar
    # el snapshot de la etapa directamente es el mismo caso. Se reconocen por
    # forma (`NN-nombre`): ni el paquete ni el snapshot conocen los nombres de
    # las etapas de un consumidor.
    # B-49/S61: el panel entero se excluye con la etapa. Las rutas se
    # resuelven desde la raíz para no depender del directorio actual: la
    # exclusión se compara después como ruta relativa al repositorio.
    local = tuple(item if item.is_absolute() else root / item for item in excludes)
    foreign = foreign_panels(root, path, local)
    panels = documentation(path, local)
    # Una exclusión que el panel ya cubre es ruido: la etapa auditada y su
    # índice forman parte del panel excluido.
    local = tuple(
        item
        for item in local
        if not any(item == panel or panel in item.parents for panel in panels)
    )
    excludes = (*local, *sorted(panels))
    head = _run(root, ["rev-parse", "--verify", "HEAD"])
    head_sha = head.stdout.strip() if head.returncode == 0 else "sin-head"
    head_tree = None
    if head_sha != "sin-head":
        resolved = _run(root, ["rev-parse", "--verify", "HEAD^{tree}"])
        if resolved.returncode == 0:
            head_tree = resolved.stdout.strip()

    relative_excludes = sorted({_relative(root, item) for item in excludes})
    work = Path(tempfile.mkdtemp(prefix="yerro-snapshot-"))
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = str(work / "index")

    def policy_paths() -> list[str]:
        """Rutas del índice temporal fuera del árbol auditado por su forma.

        B-52: es la misma pregunta que contesta `touched_files` en el diff.
        No entran en `exclude=`: la política no es una exclusión de este
        repositorio y grabarla movería la casilla de las pasadas ya escritas.
        """
        return [
            item
            for item in _cached_paths(root, env)
            if _is_excluded(_normalize_path(item), root, foreign)
        ]

    # El `dirty=` compara el árbol auditado con HEAD. Lo que la política saca
    # del árbol hay que sacarlo también de ese lado: si HEAD ya contiene
    # bytecode o una carpeta `.agents/`, commitearlo —`git add -A` en un repo
    # sin esas líneas en `.gitignore`— dejaría la pasada en `dirty=si` sin
    # haber cambiado código. Sin nada excluido en HEAD la comparación es la de
    # siempre, para no mover el `dirty=` de las pasadas ya grabadas.
    comparable = head_tree
    try:
        read_args = ["read-tree", head_sha] if head_sha != "sin-head" else ["read-tree", "--empty"]
        read = _run(root, read_args, env=env)
        if read.returncode != 0:
            raise SnapshotError(f"git read-tree falló: {read.stderr.strip()}")
        head_excluded = policy_paths()
        added = _run(root, ["add", "-A", "--", "."], env=env)
        if added.returncode != 0:
            raise SnapshotError(f"git add falló: {added.stderr.strip()}")
        _force_remove(root, env, policy_paths())
        by_argument: list[str] = []
        if relative_excludes:
            listed = _run(root, ["ls-files", "--cached", "-z", "--", *relative_excludes], env=env)
            if listed.returncode != 0:
                raise SnapshotError(f"git ls-files falló: {listed.stderr.strip()}")
            by_argument = [item for item in listed.stdout.split("\0") if item]
            _force_remove(root, env, by_argument)
        written = _run(root, ["write-tree"], env=env)
        if written.returncode != 0:
            raise SnapshotError(f"git write-tree falló: {written.stderr.strip()}")
        tree = written.stdout.strip()
        if head_excluded or relative_excludes:
            reread = _run(root, ["read-tree", head_sha], env=env)
            if reread.returncode != 0:
                raise SnapshotError(f"git read-tree falló: {reread.stderr.strip()}")
            _force_remove(root, env, head_excluded)
            # B-53: la línea base tiene que perder lo mismo que el árbol. Una
            # exclusión por argumento que cae sobre ficheros versionados —el
            # panel de una etapa o su carpeta, que se commitean— los quitaba
            # del árbol y no de HEAD, y `dirty=` decía `si` en un repo limpio.
            # Se recalcula sobre HEAD en vez de reusar `by_argument`: esa lista
            # sale del árbol de trabajo y no ve un fichero versionado ya
            # borrado, que en HEAD sigue existiendo.
            if relative_excludes:
                listed_head = _run(
                    root, ["ls-files", "--cached", "-z", "--", *relative_excludes], env=env
                )
                if listed_head.returncode != 0:
                    raise SnapshotError(f"git ls-files falló: {listed_head.stderr.strip()}")
                _force_remove(
                    root, env, [item for item in listed_head.stdout.split("\0") if item]
                )
            baseline = _run(root, ["write-tree"], env=env)
            if baseline.returncode != 0:
                raise SnapshotError(f"git write-tree falló: {baseline.stderr.strip()}")
            comparable = baseline.stdout.strip()
    finally:
        shutil.rmtree(work, ignore_errors=True)

    if comparable is not None:
        dirty = tree != comparable
    else:
        dirty = tree != EMPTY_TREE
    excluded = ",".join(relative_excludes) if relative_excludes else "ninguno"
    return f"head={head_sha} tree={tree} dirty={'si' if dirty else 'no'} exclude={excluded}"


def code_identity(value: str) -> str:
    """La parte de la identidad que describe el código auditado: el árbol.

    Solo `tree=`. No entra `dirty=`: el árbol es content-addressable y ya
    contiene todo el contenido auditado, así que el flag no añade identidad;
    solo podía romperla. B-53: un `dirty=` grabado con el cálculo viejo —que
    marcaba `si` sobre un repo limpio cuando la exclusión tocaba ficheros
    versionados— invalidaba en el validador una pasada que auditó exactamente
    el mismo árbol. Tampoco entra `head=`, que es el commit desde el que se
    partió, ni `exclude=`, que es la lista con la que se calculó: dos listas
    distintas que dejen el mismo contenido son la misma identidad. Comparar la
    lista hacía que dar de alta la etapa 03 invalidara la pasada de la 01 —el
    `exclude=` crece con una carpeta y el árbol no cambia—.
    """
    parts = SNAPSHOT_VALUE_RE.search(value.strip())
    if not parts:
        return value.strip().lower()
    return " ".join(parts.group(name).lower() for name in ("tree",))


TREE_RE = re.compile(r"tree=(?P<tree>[0-9a-f]{4,64})")


def tree_of(value: str) -> str | None:
    """El `tree=` de una identidad o de un alcance (`tree=<sha>`), si lo hay.

    Sirve para anclar una aprobación al árbol auditado sin repetir el commit
    de partida: la persona firma `alcance: tree=<sha>` y la firma sigue
    valiendo mientras el árbol no cambie.
    """
    found = TREE_RE.search(value.strip().lower())
    return found.group("tree") if found else None


SNAPSHOT_VALUE_RE = re.compile(
    r"head=(?P<head>\S+)\s+tree=(?P<tree>\S+)\s+dirty=(?P<dirty>\S+)\s+exclude=(?P<exclude>\S+)"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, nargs="?", default=Path("."))
    parser.add_argument("--exclude", type=Path, action="append", default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        value = identity(args.path, tuple(args.exclude))
    except SnapshotError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    if args.json:
        fields = dict(item.split("=", 1) for item in value.split(" "))
        fields["snapshot"] = value
        print(json.dumps(fields, ensure_ascii=False, indent=2))
    else:
        print(value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
