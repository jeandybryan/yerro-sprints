#!/usr/bin/env python3
"""Valida de forma estática artefactos de una etapa de implementación.

Uso: validate_stage.py <stage-directory>

Hay **un** contrato y **un** modo: cualquier incumplimiento es un error. No hay
modo de advertencias: convivir con dos formatos obliga a probar cada fixture dos
veces y deja vivo un formato que el contrato ya no sostiene.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from approvals import (  # noqa: E402
    DEFAULT_PATH as DEFAULT_APPROVALS,
    ApprovalError,
    baseline_of,
    load as load_approvals,
)
from snapshot import SnapshotError, code_identity, identity, repo_root # noqa: E402
from evidence import split_cells, unescape_cell # noqa: E402
from diff_scope import ( # noqa: E402
    ARCHIVOS_RE,
    DELTA_NAME_RE,
    ScopeError,
    attribute,
    compare,
    declared_in,
    scope_base,
    snapshot_head,
    stage_base,
    touched_files,
)

CA_RE = re.compile(r"^\s*-\s*\*\*(CA-\d+)\b", re.M)
DECISION_RE = re.compile(r"^\s*-\s*\*\*(S-\d+)\s+—", re.M)
CA_ORIGIN_RE = re.compile(r"\bOrigen:\s*(S-\d+)", re.I)
TEST_FIRST_RE = re.compile(r"^\s*Test-first:\s*(.+)$", re.I | re.M)
TEST_COMMAND_RE = re.compile(r"(?:^|;\s*)Test:\s*([^;\n]+)", re.I | re.M)
# `--test-name-pattern "x" test/f.mjs` filtra por nombre. Si el patrón no casa
# ningún caso del archivo, el runner sale 0 con cero pruebas ejecutadas: el
# `Test:` no puede fallar y la tarea cierra en verde sin haber probado nada.
# Pasó en tres tareas de una etapa real (T2, T7, T9): el patrón nombraba casos
# que vivían en otro archivo, y `node --test` respondió `pass 1, fail 0`.
NAME_PATTERN_RE = re.compile(
    r"--(?:test-)?name-pattern[=\s]+(?:[\"'](?P<quoted>[^\"']+)[\"']|(?P<bare>[^\s\"']+))", re.I
)
TEST_FILE_RE = re.compile(
    r"([\w./-]+\.(?:test|spec)\.[mc]?js|[\w./-]+\.test\.ts|test_[\w]+\.py|[\w]+_test\.py)"
)
# Nombres de caso por familia de runner. Basta con leer los literales: el
# validador no ejecuta nada y no adivina construcciones dinámicas.
CASE_NAME_RES = (
    re.compile(r"\b(?:test|it|describe)\(\s*[\"'`]([^\"'`]+)[\"'`]"),
    re.compile(r"^\s*def\s+(test_\w+)", re.M),
    re.compile(r"\bfunc\s+(Test\w+)\s*\(", re.M),
)
SEARCH_SKIP = {"node_modules", ".git", "dist", ".nuxt", ".output", "__pycache__"}
TRACE_RE = re.compile(r"^\s*\*\*Trazabilidad:\*\*\s*(.+)$", re.I | re.M)
E_COMMAND_RE = re.compile(r"\|\s*E-\d+\s*\|.*?\|\s*([^|]+?)\s*\|.*?\|")
TASK_RE = re.compile(
    r"^\s*-\s*\[[ xX]\]\s*((?:D\d+-)?T\d+)\b(.*?)(?=^\s*-\s*\[[ xX]\]|\Z)",
    re.M | re.S,
)
STATE_RE = re.compile(r"\*\*Estado:\*\*\s*([^\n]+)")
# Misma línea del CA: placeholder, una opción entre corchetes, o prosa.
# No basta la palabra suelta «salida» o «invariante» en el cuerpo.
CA_TYPE_RE = re.compile(
    "|".join(
        (
            r"\[condición de salida(?:\s*\|\s*invariante acumulado)?\]",
            r"\[invariante acumulado(?:\s*\|\s*condición de salida)?\]",
            r"\bsalida de etapa\b",
            r"\binvariante acumulada\b",
        )
    ),
    re.I,
)
EVIDENCE_RE = re.compile(r"estructural|conductual|sistema|ambiental", re.I)
SNAPSHOT_RE = re.compile(r"^\s*\*\*Snapshot:\*\*\s*(.+?)\s*$", re.M | re.I)
SNAPSHOT_VALUE_RE = re.compile(
    r"^head=(?:[0-9a-f]{7,40}|sin-head)\s+tree=[0-9a-f]{7,40}\s+dirty=(?:si|no)\s+exclude=\S+$",
    re.I,
)
PASS_HEADER_RE = re.compile(r"^##\s+Pasada\b[^\n]*$", re.M | re.I)
RISK_RE = re.compile(r"^\s*\*\*Riesgo:\*\*\s*(bajo|medio|alto)\b", re.M | re.I)
AUDITED_RISK_RE = re.compile(r"^\s*\*\*Riesgo auditado:\*\*\s*(bajo|medio|alto)\b", re.M | re.I)
RISK_RANK = {"bajo": 0, "medio": 1, "alto": 2}
VERDICT_RE = re.compile(r"^\s*\*\*Veredicto:\*\*\s*(.+?)\s*$", re.I | re.M)
# P18/B-38: dos veredictos. `coincide` mide conformidad con el CA; el de
# calidad responde solo por cuatro cosas del cambio y el único que cierra es
# `aceptable`.
QUALITY_VERDICT_RE = re.compile(r"^\s*\*\*Veredicto \(calidad\):\*\*\s*(.+?)\s*$", re.M | re.I)
QUALITY_VERDICTS = ("aceptable", "con hallazgos", "bloqueante")
AUDIT_PASS_RE = re.compile(r"^##\s+Pasada\b.*?$(.*?)(?=^##\s+Pasada\b|\Z)", re.M | re.S | re.I)
RUNNERS_RE = re.compile(r"^\s*\*\*Runners:\*\*\s*(.+?)\s*$", re.M | re.I)
SUITES_RE = re.compile(r"^\s*\*\*Suites de referencia:\*\*\s*(.+?)\s*$", re.M | re.I)
SENSITIVITY_RE = re.compile(r"(?:\||^)\s*Sensibilidad\s*(?:\||$)", re.I | re.M)
# P7: el presupuesto no funcional es un campo, no una sección opcional. El
# validador comprueba que las cinco líneas tengan respuesta; no juzga el
# número, que lo acuerda el humano en la conciliación.
NONFUNCTIONAL_HEADER_RE = re.compile(r"^\s*\*\*Presupuesto no funcional:\*\*", re.M | re.I)
NONFUNCTIONAL_FIELDS = (
    "Latencia",
    "Memoria",
    "Tamaño/artefacto",
    "Dependencias nuevas",
    "Rendimiento de operación crítica",
)
NO_APLICA_RE = re.compile(r"^no aplica\b\s*(?:\(([^)]*)\))?", re.I)
PLACEHOLDER_VALUE = "…"
# B-25: `Ruling: <qué> — <por qué> — <qué cuesta>`. Las tres partes son
# obligatorias; dos guiones largos separan tres tramos no vacíos. Se acepta
# también `--` porque un agente puede escribir ASCII en un archivo markdown.
RULING_RE = re.compile(r"^\s*Ruling:\s*(.+?)\s*$", re.I | re.M)
RULING_SEPARATOR_RE = re.compile(r"\s+(?:—|--|–)\s+")
# B-26: la marca de categoría 2 lleva identificador (R1, R2…) para que su
# resolución en la auditoría se cruce por ID y no por conteo.
SUBJECT_RE = re.compile(r"\*\*Sujeto a revisión([^*]*):\*\*[ \t]*(.*?)[ \t]*$", re.I | re.M)
SUBJECT_ID_RE = re.compile(r"R\d+", re.I)
SUBJECT_REVIEW_SECTION = "### Rulings revisados"
SUBJECT_RESOLVED_RE = re.compile(r"^\s*-\s*(aceptado|hallazgo)\s+(R\d+)\b", re.I | re.M)
# P17: interfaces entre tareas. Solo se exigen cuando la etapa tiene más de una
# tarea; un `Consume: ninguna` explícito es una respuesta válida.
# `[ \t]`, no `\s`: un `Consume:` vacío no debe "leerse" en la línea siguiente.
CONSUME_RE = re.compile(r"^[ \t]*Consume:[ \t]*(\S.*?)[ \t]*$", re.I | re.M)
PRODUCE_RE = re.compile(r"^[ \t]*Produce:[ \t]*(\S.*?)[ \t]*$", re.I | re.M)
NO_DEMOSTRADA_RE = re.compile(r"no demostrada", re.I)

# Presupuesto de deltas por riesgo. El default no se inventa: está calibrado
# con lo medido hasta hoy y **solo** se sobrescribe con motivo escrito.
DELTA_BUDGET_BY_RISK = {"bajo": 2, "medio": 1, "alto": 1}
BUDGET_RE = re.compile(r"^\s*\*\*Presupuesto de deltas:\*\*\s*(\d+)", re.M | re.I)
BUDGET_REASON_RE = re.compile(
    r"^\s*\*\*Motivo del presupuesto:\*\*\s*(\S.*)$", re.M | re.I
)
CROSSES_RE = re.compile(
    r"^\s*\*\*Cruza riesgo:\*\*\s*(s[íi]|no)\b(?:\s*[—-]\s*(.*))?$", re.M | re.I
)
# B-35 exige **ver el rojo**, no nombrar la palabra «mutante». Por eso se lee
# el resultado declarado: `mutante: X → verde` es un mutante que el test no
# detectó, y es exactamente el falso cierre que este gate persigue.
MUTANT_RE = re.compile(r"\bmutante\s*:([^;|]*)", re.I)
INJECTED_RE = re.compile(
 r"\b(?:fallo inyectado|oráculo alterado|inyectar(?:lo)?)\s*:?([^;|]*)", re.I
)
MUTATION_OBSERVED_RE = re.compile(r"\brojo\b", re.I)
MUTATION_SURVIVED_RE = re.compile(r"\b(?:verde|verdes)\b", re.I)
# Un mutante de **cableado** puede sobrevivir sin que la prueba deje de medir la
# conducta: el arnés inyecta el import o el símbolo que el mutante quita, así
# que el cambio no llega a lo que el usuario observa. La limitación se declara
# en la celda `Limitación` de la misma fila del ledger; fuera de esa marca, un
# `verde` sigue siendo un superviviente de conducta. El gate no se rebaja: el
# ledger sigue exigiendo al menos un mutante de conducta en rojo.
HARNESS_LIMIT_RE = re.compile(r"limitaci[oó]n\s+del\s+arn[eé]s", re.I)
DELTA_IDS_RE = re.compile(r"^\s*\*\*Deltas:\*\*\s*(.+?)\s*$", re.M | re.I)

# Comandos que devuelven 0 sin observar comportamiento alguno. Se comparan por
# palabra inicial y se exige que *todas* las partes encadenadas estén aquí:
# `pytest -q && true` no es decorativo, `true && :` sí.
DECORATIVE = {
    "true", "false", ":", "exit", "echo", "printf", "sleep", "cat", "ls",
    "pwd", "cd", "test",
}
CHAIN_RE = re.compile(r"\s*(?:&&|\|\||;)\s*")
WRAPPER_RE = re.compile(r"^(?:bash|sh|zsh)\s+-c\s+(.*)$", re.I | re.S)
TRIVIAL_PY_RE = re.compile(r"^python[0-9.]*\s+-c\s+['\"]?(?:pass|exit\s*\(?\s*0?\s*\)?)['\"]?$", re.I)


class Result:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def require(self, ok: bool, text: str) -> None:
        if not ok:
            self.errors.append(text)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def split_row(line: str) -> list[str]:
    return split_cells(line)

def parse_excludes(snapshot: str) -> tuple[Path, ...]:
    """Rutas excluidas declaradas en el snapshot canónico."""
    match = re.search(r"\bexclude=(\S+)", snapshot, re.I)
    if not match or match.group(1).lower() == "ninguno":
        return ()
    return tuple(Path(item) for item in match.group(1).split(",") if item)


SNAPSHOT_PARTS_RE = re.compile(
    r"head=(?P<head>\S+)\s+tree=(?P<tree>\S+)\s+dirty=(?P<dirty>\S+)\s+exclude=(?P<exclude>\S+)",
    re.I,
)

def same_identity(recorded: str, current: str) -> bool:
    """¿Las dos líneas describen el mismo árbol auditado?

    Se delega en `snapshot.code_identity`: la identidad es el `tree=`, y
    `head=` es el commit desde el que se partió. Comparar `head=` hace que un
    commit que solo escribe la etapa, el índice del panel o la aprobación
    —rutas excluidas del árbol— invalide una pasada que auditó exactamente el
    mismo código, y manda a reauditar sin que nada haya cambiado. El `dirty=`
    tampoco se compara: el árbol ya contiene el contenido, y el flag grabado
    por el cálculo viejo podía ser falso (B-53).
    """
    return code_identity(recorded) == code_identity(current)


def snapshot_mismatch(recorded: str, current: str) -> str:
    """Explica la diferencia en vez de mandar a reauditar sin salida.

    El validador excluye siempre `.yerro/approvals.yml` y el índice del panel
    de la etapa; si la pasada no los excluyó, la identidad no coincide aunque
    el árbol sea el mismo. Decir "reauditar" ahí manda a repetir una pasada
    que fallaría igual, y recomendar una exclusión que la pasada ya tiene
    esconde el motivo real.
    """
    before = SNAPSHOT_PARTS_RE.search(recorded)
    after = SNAPSHOT_PARTS_RE.search(current)
    if not before or not after:
        return f"la pasada auditó {recorded} y el árbol actual es {current}; reauditar"
    same_tree = before.group("tree").lower() == after.group("tree").lower()
    same_head = before.group("head").lower() == after.group("head").lower()
    same_excludes = before.group("exclude").lower() == after.group("exclude").lower()
    declared = {
        item for item in before.group("exclude").lower().split(",") if item and item != "ninguno"
    }
    missing_approvals = str(DEFAULT_APPROVALS).lower() not in declared
    command = (
        "`snapshot.py <repo> --exclude <feature-root> "
        f"--exclude {DEFAULT_APPROVALS}`"
    )
    if same_tree and not same_head:
        return (
            f"la pasada auditó {recorded} y el árbol actual es {current}; el árbol "
            f"auditado es el mismo (tree= coincide) y solo cambió el "
            f"commit de partida, que no forma parte de la identidad"
        )
    if same_tree and same_head:
        return f"la pasada auditó {recorded} y el árbol actual es {current}; reauditar"
    if missing_approvals:
        return (
            f"la pasada auditó {recorded} y el árbol actual es {current}; el árbol cambió, "
            f"así que hay que reauditar, y el snapshot nuevo debe excluir {DEFAULT_APPROVALS} "
            f"(el validador lo excluye siempre): {command}"
        )
    return (
        f"la pasada auditó {recorded} y el árbol actual es {current}; el árbol auditado "
        "cambió, así que hay que reauditar sobre el contenido actual. La identidad es el "
        f"árbol (`tree=`), no el commit ni la lista de exclusiones: {command}"
    )


def snapshot_value(raw: str) -> str | None:
    """La salida canónica de `snapshot.py`, con o sin los backticks del ledger.

    El resto de campos del `AUDIT.md` se escriben en Markdown libre; el
    snapshot se escribía desnudo porque el patrón lo exigía. Un `**Snapshot:**`
    entre backticks es la misma identidad y no debe perder una pasada de
    diagnóstico por el delimitador.
    """
    value = raw.strip()
    if len(value) >= 2 and value.startswith("`") and value.endswith("`"):
        value = value[1:-1].strip()
    return value if SNAPSHOT_VALUE_RE.match(value) else None


def pass_label(headers: list[str], index: int, total: int) -> str:
    """Nombre legible de la pasada que fija el árbol."""
    if len(headers) == total and 0 <= index < len(headers):
        return headers[index].lstrip("#").strip() or f"pasada {index + 1}"
    return f"pasada {index + 1}"


def authoritative_pass(passes: list[str]) -> int | None:
    """Índice de la última pasada que declara veredicto.

    Una nota final sin `**Veredicto:**` no fija el árbol que se auditó; la
    pasada que manda sigue siendo la última que sí lo declaró.
    """
    for index in range(len(passes) - 1, -1, -1):
        if VERDICT_RE.search(passes[index]):
            return index
    return len(passes) - 1 if passes else None


def recorded_snapshot(passes: list[str], index: int | None) -> str | None:
    """Snapshot de la pasada indicada, o de la anterior que lo traiga.

    La comparación usa la última pasada escrita, sea `coincide` o
    `no coincide`: el snapshot describe contra qué árbol se auditó, no solo
    qué árbol cerró. Si esa pasada no lo declara, se cae a la anterior para no
    convertir una nota sin snapshot en un falso cierre; la falta de snapshot
    en una pasada que cierra ya la reporta la comprobación estructural.
    """
    if index is None:
        return None
    for cursor in range(index, -1, -1):
        values = [
            value
            for value in (snapshot_value(item) for item in SNAPSHOT_RE.findall(passes[cursor]))
            if value
        ]
        if values:
            return values[-1]
    return None


def find_test_file(stage: Path, relative: str) -> Path | None:
    """Localiza el archivo de pruebas que nombra un `Test:`.

    El comando suele encadenar `cd console &&`, así que la ruta es relativa a
    un subdirectorio que el validador no ejecuta. Se busca primero junto a la
    etapa, después en sus ancestros y por último por sufijo en el repositorio,
    sin entrar en `node_modules` ni en artefactos de build. Si no aparece, la
    regla no opina: una fixture no tiene por qué traer el árbol de pruebas.
    """
    candidates = [stage / relative]
    for ancestor in stage.parents:
        candidates.append(ancestor / relative)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    root = stage.parent
    for current in [stage, *stage.parents]:
        if (current / ".git").exists():
            root = current
            break
    for base, dirs, files in __import__("os").walk(root):
        dirs[:] = [item for item in dirs if item not in SEARCH_SKIP]
        for name in files:
            found = Path(base) / name
            if found.as_posix().endswith("/" + relative.replace("\\", "/")):
                return found
    return None


def case_names(path: Path) -> list[str]:
    text = read(path)
    names: list[str] = []
    for pattern in CASE_NAME_RES:
        names.extend(pattern.findall(text))
    return names


def check_pattern_has_cases(result: Result, task_id: str, command: str, stage: Path) -> None:
    """Un `Test:` filtrado por nombre tiene que casar al menos un caso."""
    pattern = NAME_PATTERN_RE.search(command)
    if not pattern:
        return
    for relative in TEST_FILE_RE.findall(command):
        found = find_test_file(stage, relative)
        if found is None:
            continue
        name = pattern.group("quoted") or pattern.group("bare")
        names = case_names(found)
        if names and not any(name in case for case in names):
            result.errors.append(
                f"{task_id} filtra `Test:` con el patrón «{name}», que no casa ningún caso de "
                f"{relative}: el runner saldría 0 sin ejecutar nada. Apunta el patrón a un caso "
                "de ese archivo o cambia el archivo"
            )
        return


def declarative_command(command: str) -> bool:
    """¿El comando es trivio disfrazado? Se mira cada parte encadenada."""
    for part in CHAIN_RE.split(command.strip()):
        part = part.strip()
        if not part:
            continue
        wrapped = WRAPPER_RE.match(part)
        if wrapped:
            part = wrapped.group(1).strip()
        if TRIVIAL_PY_RE.match(part):
            continue
        head = re.split(r"\s+", part, maxsplit=1)[0]
        # `exit 0` devuelve verde incondicional y no observa nada. La sufijación
        # con `test` no salva: `npm test` no está en DECORATIVE, así que nunca
        # llega a esta rama.
        if head in DECORATIVE:
            continue
        return False
    return True


def declared_runners(conciliation: str) -> list[str]:
    """Runners que la conciliación declara, separados por `|` o comas.

    Cada entrada es el comando del runner, no una frase: `curl (contra el
    servidor de desarrollo)` declara `curl` y deja la aclaración fuera, que es
    el mismo comando que la tarea escribe en `Test:`. Un paréntesis final es
    la aclaración en la forma que una persona escribe sin pensarlo; dejar que
    entre en el nombre convertía en aviso un `Test:` correcto.
    """
    match = RUNNERS_RE.search(conciliation)
    if not match:
        return []
    items = [item.strip() for item in re.split(r"[|,]", match.group(1)) if item.strip()]
    return [re.sub(r"\s*\([^)]*\)\s*$", "", item).strip() for item in items]


def declares_approvals(snapshot: str) -> bool:
    """¿La pasada declara que excluyó el archivo de aprobación?

    El validador lo excluye siempre. Si la línea grabada no lo nombra, el árbol
    auditado sigue siendo el actual —la exclusión se aplica igual— pero el
    snapshot miente sobre cómo se calculó: se avisa y no se bloquea.
    """
    declared = str(DEFAULT_APPROVALS).replace("\\", "/").lower()
    return any(str(item).replace("\\", "/").lower() == declared for item in parse_excludes(snapshot))


def runner_command(command: str) -> str:
    """El comando sin los acentos que lo envuelven.

    La plantilla escribe cada comando entre acentos abiertos y muchas personas
    los copian dentro de `Test:`. El acento es marcado, no parte del comando:
    compararlo crudo convertía en aviso un `Test:` correcto.
    """
    stripped = command.strip().strip("`").strip()
    return stripped

def is_runner(command: str, runners: list[str]) -> bool:
    command = runner_command(command)
    return any(command.startswith(runner) for runner in runners)


def checkpoint_approval(repo: Path, stage: Path, snapshot: str) -> bool:
    """¿Hay una aprobación humana de esta etapa para este snapshot?

    Se lee del archivo versionado, nunca de `AUDIT.md`: una marca que el agente
    puede escribir no distingue una firma de una invención.
    """
    try:
        approvals = load_approvals(repo)
    except ApprovalError as error:
        raise SystemExit(f"ERROR: {error}") from None
    return any(
        item.stage == stage.name and item.covers(snapshot) for item in approvals
    )

def checkpoint_plan(repo: Path, stage: Path, baseline: str) -> bool:
    """¿La persona firmó este baseline al cerrar la conciliación?

    La firma de plan es la que hace que el ciclo no se detenga dos veces: se
    pide una vez, cuando el alcance todavía se puede cambiar barato, y en
    `riesgo bajo` cubre también el cierre. En `medio` y `alto` el árbol sigue
    necesitando su propia firma: el riesgo decide cuánta aceptación humana
    pide la etapa, no solo cuánta evidencia.
    """
    try:
        approvals = load_approvals(repo)
    except ApprovalError as error:
        raise SystemExit(f"ERROR: {error}") from None
    return any(
        item.stage == stage.name and item.covers_plan(baseline) for item in approvals
    )


def check_task_body(
    result: Result,
    task_id: str,
    body: str,
    declared: list[str],
    stage: Path,
) -> None:
    """Lo que toda tarea de la etapa declara, sea principal o de delta.

    Un delta cierra un hueco contra el baseline: sus tareas se verifican con
    las mismas pruebas y el mismo oráculo que las principales. Aplicar el
    contrato solo a `TAREAS.md` dejaría que la corrección acotada fuera la
    única tarea sin `Test-first:` ni `Test:`.
    """
    result.require(bool(re.search(r"CA-\d+", body)), f"{task_id} no enlaza CA-NN")
    # B-25: un ruling sin coste oculta la decisión. Las tres partes se
    # exigen por separado para que el error diga cuál falta.
    for ruling in RULING_RE.findall(body):
        parts = [item for item in RULING_SEPARATOR_RE.split(ruling) if item.strip()]
        result.require(
            len(parts) >= 3,
            f"{task_id} tiene un `Ruling:` sin las tres partes "
            "(<qué> — <por qué> — <qué cuesta>); un ruling sin coste es una decisión oculta",
        )
    result.require(bool(TEST_FIRST_RE.search(body)), f"{task_id} no declara Test-first:")
    result.require(bool(TEST_COMMAND_RE.search(body)), f"{task_id} no declara Test:")
    # B-48: `**Archivos:**` no es opcional. `diff_scope` atribuye con esa
    # lista, y una tarea que no la escribe deja su parte sin declarar. El aviso
    # «etapa sin migrar» de `diff_scope.py` solo se ve cuando ya hay diff; aquí
    # se exige en la tarea, antes de medir nada.
    result.require(
        bool(ARCHIVOS_RE.search(body)),
        f"{task_id} no declara `**Archivos:**`; derívalo de su CA, "
        "nunca del diff ya producido",
    )
    for command in TEST_COMMAND_RE.findall(body):
        result.require(
            not declarative_command(command),
            f"{task_id} declara un Test: decorativo ({command.strip()}): no observa comportamiento",
        )
        check_pattern_has_cases(result, task_id, command, stage)
        if declared and not is_runner(command, declared):
            result.warnings.append(
                f"{task_id}: Test: no empieza por un runner declarado en **Runners:**"
            )
    verification = re.search(r"Verificar:\s*(.*)", body, re.I)
    result.require(bool(verification), f"{task_id} no contiene Verificar:")
    if verification:
        value = verification.group(1)
        result.require(bool(EVIDENCE_RE.search(value)), f"{task_id} no declara nivel")
        result.require(
            ";" in value or "oráculo" in value.lower(),
            f"{task_id} no separa procedimiento y oráculo",
        )


def delta_ids(audit: str) -> list[str]:
    """IDs de delta declarados por la pasada (`**Deltas:** D1, D2`).

    No se cuentan las apariciones de la palabra en prosa: un texto puede
    explicar la diferencia entre un delta y una reapertura sin declarar deltas.
    """
    match = DELTA_IDS_RE.search(audit)
    if not match:
        return []
    return [item for item in re.split(r"[,\s]+", match.group(1)) if item]


def mutation_verdicts(ledger: str) -> list[str]:
    """Qué declaró cada prueba de mutación del ledger: `rojo`, `verde` o `cableado`.

    Una prueba de mutación sirve si el código mutado **rompió** el test. Se
    devuelve el veredicto por prueba, no un booleano, para que el mensaje diga
    cuál sobrevivió.

    Un `verde` en una fila que declara `Limitación del arnés:` es un mutante de
    **cableado**, no de conducta: el arnés inyecta el símbolo que el mutante
    quita y el cambio no altera lo que el usuario observa. Se separa para no
    convertir esa propiedad del arnés en una falsa prueba de que la prueba no
    mide la conducta. La marca va en la celda `Limitación` de la misma fila:
    asociarla por cercanía es lo que evita absolver a un mutante de conducta
    que también quedó verde.
    """
    verdicts: list[str] = []
    for line in ledger.splitlines():
        wiring = HARNESS_LIMIT_RE.search(line) is not None
        for regex in (MUTANT_RE, INJECTED_RE):
            for text in regex.findall(line):
                # `mutante: X → rojo esperado` no es una observación.
                if re.search(r"\besperad[oa]\b", text, re.I):
                    verdicts.append("esperado")
                elif MUTATION_OBSERVED_RE.search(text):
                    verdicts.append("rojo")
                elif MUTATION_SURVIVED_RE.search(text):
                    verdicts.append("cableado" if wiring else "verde")
                else:
                    verdicts.append("sin resultado")
    return verdicts


def current_ledger_rows(audit: str) -> list[str]:
    """Filas E-NN de la pasada que decide, no de las anteriores.

    La sensibilidad y el mutante observado juzgan el árbol vigente: la
    pasada que lo auditó. El ledger completo conserva la historia —el
    mutante superviviente que una pasada anterior midió y el delta siguiente
    corrigió—, y leerlo entero deja el bloqueo para siempre: la fila vieja
    sigue allí aunque la nueva la sustituya. Es el mismo criterio que
    `recorded_snapshot()` y `evidence.py verify`, que ya toman la última
    pasada. Sin encabezados `## Pasada` el documento entero es la pasada.
    """
    passes = AUDIT_PASS_RE.findall(audit)
    if not passes:
        return ledger_rows(audit)
    # Una nota final sin `**Veredicto:**` no decide: la pasada vigente es la
    # última que sí lo declara, la misma que fija el snapshot (`authoritative_pass`).
    index = authoritative_pass(passes)
    return ledger_rows(passes[index] if index is not None else passes[-1])


def risk_evidence_gaps(risk: str, audit: str) -> list[str]:
    """Lo que el nivel de riesgo exige en el ledger y todavía no está.

    La sensibilidad se exige siempre (B-23); el riesgo solo añade fondo:
    un caso límite declarado por encima de `bajo` y una prueba de mutación
    observada en rojo por encima de `alto` (B-35, sin herramienta obligatoria).

    Sin auditoría no hay ledger que juzgar: una etapa que se está
    implementando todavía no tiene pasada, y `implement-stage` ejecuta este
    validador como comprobación antes del relevo. Exigir el fondo ahí deja un
    error que solo se silencia escribiendo una auditoría, que es justo lo que
    esa fase no puede hacer.
    """
    if not risk or not audit.strip():
        return []
    gaps: list[str] = []
    ledger = "\n".join(current_ledger_rows(audit))
    text = ledger.lower()
    if risk in ("medio", "alto") and not (
        "límite" in text or "limite" in text or "negativo" in text
    ):
        gaps.append(
            f"riesgo {risk}: el ledger no declara un caso límite ni un negativo demostrado"
        )
    if risk == "alto":
        verdicts = mutation_verdicts(ledger)
        # Un mutante verde en cualquier CA crítico invalida el fondo aunque otro
        # CA tenga mutante rojo: los rojos no compensan los supervivientes. Un
        # `cableado` declarado no es un superviviente de conducta, pero tampoco
        # compensa: el ledger sigue necesitando un rojo de conducta.
        if not verdicts:
            gaps.append(
                "riesgo alto: ningún CA crítico registra `mutante:` (o fallo inyectado) con resultado rojo"
            )
        elif "verde" in verdicts:
            gaps.append(
                "riesgo alto: una prueba de mutación declara el resultado `verde` "
                "(el mutante sobrevivió); cada CA crítico exige ver el rojo. Si el "
                "mutante es de cableado y el arnés lo inyecta, la fila lo declara "
                "con `Limitación del arnés:`"
            )
        elif "esperado" in verdicts or "sin resultado" in verdicts:
            gaps.append(
                "riesgo alto: una prueba de mutación no declara el resultado observado; "
                "`rojo esperado` es una predicción, no una observación (B-35)"
            )
        elif "rojo" not in verdicts:
            detalle = ", ".join(sorted(set(verdicts)))
            gaps.append(
                f"riesgo alto: la prueba de mutación no observó el rojo ({detalle}); "
                "un mutante que sobrevive dice que el test no prueba el comportamiento"
            )
    return gaps


def crosses_risk_gate(audit: str, deltas: int, budget: int) -> bool:
    """¿La pasada declaró explícitamente que baja el criterio más exigente?"""
    match = CROSSES_RE.search(audit)
    if match and match.group(1).lower().startswith("s"):
        return True
    # Sin la marca, un delta por encima del presupuesto es una bajada implícita:
    # el delta es la corrección acotada, no un permiso para ignorar el nivel.
    return deltas > budget


def ledger_rows(audit: str) -> list[str]:
    """Filas de datos del ledger de evidencia (las que empiezan por `| E-NN`)."""
    return [
        line for line in audit.splitlines()
        if re.match(r"^\s*\|\s*E-\d+\s*\|", line)
    ]


def suite_motivo(conciliation: str) -> bool:
    """Motivo escrito para declarar `ninguna` como suite de referencia."""
    return re.search(r"^\s*\*\*Motivo de la suite:\*\*\s*\S", conciliation, re.M | re.I) is not None


def nonfunctional_gaps(conciliation: str) -> list[str]:
    """P7: cada línea del presupuesto no funcional se rellena o se motiva.

    Sin el bloque, `no aplica` no se distingue de «nadie lo pensó». El
    validador exige la respuesta, no el número: el umbral lo acuerda el humano
    y la auditoría lo mide.
    """
    if not NONFUNCTIONAL_HEADER_RE.search(conciliation):
        return [
            "CONCILIACION.md no declara **Presupuesto no funcional:** "
            "(cada una de las cinco líneas se rellena o se marca `no aplica (motivo)`)"
        ]
    gaps: list[str] = []
    for field in NONFUNCTIONAL_FIELDS:
        match = re.search(
            rf"^\s*[-*]\s*{re.escape(field)}:\s*(.*?)\s*$", conciliation, re.M | re.I
        )
        if not match:
            gaps.append(f"**Presupuesto no funcional:** no declara `{field}:`")
            continue
        value = match.group(1).strip()
        if not value:
            gaps.append(f"**Presupuesto no funcional:** `{field}:` queda vacío")
            continue
        if PLACEHOLDER_VALUE in value:
            gaps.append(
                f"**Presupuesto no funcional:** `{field}:` conserva la plantilla "
                "(`…`): escribir el umbral o `no aplica (motivo)`"
            )
            continue
        no_aplica = NO_APLICA_RE.match(value)
        if no_aplica:
            motive = (no_aplica.group(1) or "").strip()
            if not motive or motive.lower() == "motivo":
                gaps.append(
                    f"**Presupuesto no funcional:** `{field}:` dice `no aplica` "
                    "sin motivo: sustituir `motivo` por la razón"
                )
    return gaps

def reference_suites(conciliation: str) -> list[str] | None:
    """Comandos de `**Suites de referencia:**`, o None si el campo no está.

    `ninguna` solo vale con motivo escrito: es la misma forma que el contrato
    usa para un presupuesto ampliado, y evita que «no ejecuté nada» pase en
    silencio.
    """
    match = SUITES_RE.search(conciliation)
    if not match:
        return None
    values = [item.strip() for item in match.group(1).split(",") if item.strip()]
    if not values:
        return None
    if len(values) == 1 and values[0].strip("`*. ").lower() == "ninguna":
        return [] if suite_motivo(conciliation) else ["ninguna"]
    return [value.strip("`") for value in values]


def ledger_commands(audit: str) -> str:
    """Texto de la columna `Procedimiento/comando` de cada fila del ledger.

    Se compara por subcadena: el ledger escribe el comando con su invocación
    completa, así que contenerlo basta para demostrar que se ejecutó.
    El `|` del comando viaja escapado (`\|`) porque Markdown lo exige; se
    deshace aquí, después de partir la fila, o el comando llega mutilado.
    """
    rows = []
    for row in ledger_rows(audit):
        cells = [unescape_cell(cell.strip("`")) for cell in split_cells(row)]
        if len(cells) >= 3:
            rows.append(cells[2])
    return "\n".join(rows)


def sensitivity_cell(row: str, audit: str) -> str:
    """Valor de la celda `Sensibilidad` de una fila del ledger, o "" si no hay."""
    header = next(
        (line for line in audit.splitlines() if SENSITIVITY_RE.search(line) and "|" in line),
        "",
    )
    if not header:
        return ""
    names = [cell.strip().lower() for cell in split_row(header)]
    if "sensibilidad" not in names:
        return ""
    cells = split_row(row)
    at = names.index("sensibilidad")
    return cells[at] if at < len(cells) else ""


def stage_index_estado(index: str, stage_name: str) -> str | None:
    """Celda Estado de la etapa en el índice, identificada por el enlace de Carpeta."""
    header: list[str] | None = None
    for line in index.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = split_row(line)
        if "Conciliación" in cells and "Estado" in cells and "Carpeta" in cells:
            header = cells
            break
    if header is None:
        return None
    folder_at = header.index("Carpeta")
    state_at = header.index("Estado")
    link = f"]({stage_name}/"
    for line in index.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = split_row(line)
        if folder_at >= len(cells) or state_at >= len(cells):
            continue
        if link in cells[folder_at]:
            return cells[state_at]
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", type=Path)
    parser.add_argument(
        "--repo",
        type=Path,
        help="verifica que el snapshot de la última pasada coincide con el árbol actual",
    )
    args = parser.parse_args()

    stage = args.stage.resolve()
    result = Result()
    conciliation, tasks, audit = (
        read(stage / name) for name in ("CONCILIACION.md", "TAREAS.md", "AUDIT.md")
    )
    # Un delta es una lista de tareas, no un relato: sus tareas producen
    # archivos y necesitan la misma declaración que las principales. Leerlos
    # solo para el alcance dejaría `D01-T1` sin `Test-first:` ni `Test:`,
    # justo la tarea que la auditoría escribió para cerrar el hueco.
    delta_lists = [
        (path.name, read(path))
        for path in stage.glob("TAREAS-delta-*.md")
        if DELTA_NAME_RE.match(path.name)
    ]
    delta_lists.sort(key=lambda item: int(DELTA_NAME_RE.match(item[0]).group(1)))
    result.require(bool(conciliation), "falta CONCILIACION.md")
    if not conciliation:
        return finish(result)

    state = STATE_RE.search(conciliation)
    closed = bool(state and "cerrada" in state.group(1).lower())
    ca_ids = CA_RE.findall(conciliation)
    result.require(bool(ca_ids), "no hay CA-NN en CONCILIACION.md")
    decision_ids = DECISION_RE.findall(conciliation)
    result.require(bool(decision_ids), "no hay decisiones S-NN en CONCILIACION.md")
    result.require(len(decision_ids) == len(set(decision_ids)), "hay IDs S-NN duplicados")
    result.require(len(ca_ids) == len(set(ca_ids)), "hay IDs CA duplicados")

    declared_risk = RISK_RE.search(conciliation)
    if closed:
        result.require(
            bool(declared_risk),
            "conciliación cerrada sin **Riesgo:** bajo|medio|alto congelado",
        )

    for ca in ca_ids:
        line = next((item for item in conciliation.splitlines() if f"**{ca}" in item), "")
        result.require(
            bool(CA_TYPE_RE.search(line)),
            f"{ca} no declara tipo condición de salida/invariante acumulado; "
            "la forma que el validador acepta es `**CA-NN — [condición de salida]:**` "
            "(o `[invariante acumulado]`), con el tipo entre corchetes",
        )
        result.require(
            bool(CA_ORIGIN_RE.search(line)),
            f"{ca} no enlaza una decisión S-NN mediante Origen:",
        )
        result.require(bool(EVIDENCE_RE.search(line)), f"{ca} no declara nivel de evidencia")

    # P7: un presupuesto que nadie escribió no restringe nada. Se exige en toda
    # conciliación, no solo al cerrar: es un campo del corte, y descubrirlo en
    # la auditoría lo convierte en papeleo de última hora.
    for gap in nonfunctional_gaps(conciliation):
        result.require(False, gap)

    task_bodies: dict[str, str] = {}
    declared = declared_runners(conciliation)
    if closed:
        result.require(bool(tasks), "conciliación cerrada sin TAREAS.md")
    if tasks:
        principal = re.search(r"\*\*Principal:\*\*\s*sí", tasks, re.I)
        result.require(bool(principal), "TAREAS.md no declara Principal: sí")
        for task_id, body in TASK_RE.findall(tasks):
            task_bodies[task_id] = body
            check_task_body(result, task_id, body, declared, stage)
        # Cada delta se juzga con el mismo contrato que la lista principal:
        # el delta es la corrección acotada, no una lista de segunda.
        for name, delta in delta_lists:
            result.require(bool(delta.strip()), f"{name} está vacío")
            duplicated = sorted(
                {task_id for task_id, _ in TASK_RE.findall(delta)} & set(task_bodies)
            )
            result.require(
                not duplicated,
                f"{name} repite el ID de tarea {', '.join(duplicated)}: "
                "cada delta numera los suyos como D0N-TN",
            )
            for task_id, body in TASK_RE.findall(delta):
                task_bodies[task_id] = body
                check_task_body(result, task_id, body, declared, stage)
        # P17: una etapa con varias tareas necesita decir qué firma recibe cada
        # una de las anteriores. Un subagente no debe adivinar nombres.
        if len(TASK_RE.findall(tasks)) > 1:
            for task_id, body in task_bodies.items():
                result.require(
                    bool(CONSUME_RE.search(body)),
                    f"{task_id} no declara `Consume:` en Interfaces: una etapa con "
                    "varias tareas exige qué firma recibe (`ninguna` si no consume)",
                )
                result.require(
                    bool(PRODUCE_RE.search(body)),
                    f"{task_id} no declara `Produce:` en Interfaces: las tareas "
                    "posteriores necesitan nombres y tipos exactos",
                )

        # B-26: un ruling de categoría 2 cambia algo observable. El auditor lo
        # revisa con artefactos, no con memoria (B-32), y mientras no lo acepte
        # o lo convierta en hallazgo, el cierre no pasa. El cruce es por ID:
        # contar resoluciones dejaría dos `aceptado` tapando una marca sin leer.
        marks: list[tuple[str, str]] = []
        for task_id, body in task_bodies.items():
            for match in SUBJECT_RE.finditer(body):
                raw = match.group(1).strip()
                text = match.group(2).strip()
                found = SUBJECT_ID_RE.findall(raw)
                valid_id = len(found) == 1 and raw == found[0]
                marks.append((task_id, found[0].upper() if valid_id else ""))
                if not valid_id:
                    result.require(
                        False,
                        f"{task_id}: `**Sujeto a revisión{raw}:**` necesita un "
                        "identificador (`**Sujeto a revisión R1:**`) para que la "
                        "auditoría pueda resolverlo",
                    )
                result.require(
                    bool(text),
                    f"{task_id}: `**Sujeto a revisión{raw}:**` no describe qué "
                    "cambió ni qué cuesta; no hay nada que revisar",
                )
        mark_ids = [rid for _, rid in marks if rid]
        repeated = sorted({rid for rid in mark_ids if mark_ids.count(rid) > 1})
        result.require(
            not repeated,
            f"identificadores de sujeto a revisión duplicados: {', '.join(repeated)}; "
            "cada marca necesita el suyo",
        )
        if marks:
            reviewed = audit.split(SUBJECT_REVIEW_SECTION, 1)
            result.require(
                len(reviewed) > 1,
                f"AUDIT.md no tiene «{SUBJECT_REVIEW_SECTION}» y hay {len(marks)} "
                "ruling(s) de categoría 2 (`**Sujeto a revisión R1:**`) sin revisar",
            )
            if len(reviewed) > 1:
                resolved = [rid.upper() for _, rid in SUBJECT_RESOLVED_RE.findall(reviewed[1])]
                twice = sorted({rid for rid in resolved if resolved.count(rid) > 1})
                result.require(
                    not twice,
                    f"«{SUBJECT_REVIEW_SECTION}» resuelve dos veces {', '.join(twice)}",
                )
                missing = sorted(set(mark_ids) - set(resolved))
                result.require(
                    not missing,
                    f"«{SUBJECT_REVIEW_SECTION}» no resuelve {', '.join(missing)}: "
                    "cada marca se acepta o se convierte en hallazgo",
                )
                unknown = sorted(set(resolved) - set(mark_ids))
                result.require(
                    not unknown,
                    f"«{SUBJECT_REVIEW_SECTION}» resuelve {', '.join(unknown)}, que "
                    "ninguna tarea marca como sujeto a revisión",
                )
        result.require(bool(task_bodies), "TAREAS.md no contiene tareas implementables")
        # Los duplicados dentro de una lista se pierden al construir el dict:
        # se cuentan sobre los artefactos. El cruce principal ↔ delta lo
        # comprueba el bucle de deltas.
        for name, source in [("TAREAS.md", tasks), *delta_lists]:
            ids = [task_id for task_id, _ in TASK_RE.findall(source)]
            repeated = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
            result.require(
                not repeated,
                f"{name} repite el ID de tarea {', '.join(repeated)}",
            )
        for ca in ca_ids:
            result.require(
                any(re.search(rf"\b{re.escape(ca)}\b", body) for body in task_bodies.values()),
                f"{ca} no tiene tarea trazable",
            )

    verdicts = VERDICT_RE.findall(audit)
    has_coincide = any(item.strip().lower() == "coincide" for item in verdicts)
    passes = AUDIT_PASS_RE.findall(audit) or ([audit] if audit else [])
    coincide_passes: list[str] = []
    last_verdict = ""
    for body in passes:
        found = [item.strip().lower() for item in VERDICT_RE.findall(body)]
        last_verdict = found[-1] if found else ""
        if last_verdict == "coincide":
            coincide_passes.append(body)
    # B-38: la pasada que cierra no solo cumple el CA: dice si el cambio
    # duplica, sobre-abstrae, calla errores o prueba mocks. `con hallazgos` se
    # corrige con un delta; `bloqueante` reabre la conciliación.
    if last_verdict == "coincide":
        quality = [item.strip().lower() for item in QUALITY_VERDICT_RE.findall(passes[-1])]
        if not quality:
            result.require(
                False,
                "AUDIT coincide sin **Veredicto (calidad):** "
                "aceptable|con hallazgos|bloqueante: cumplir el CA no demuestra "
                "que el cambio no duplique, sobre-abstraiga o calle errores (B-38)",
            )
        else:
            unknown = sorted(item for item in quality if item not in QUALITY_VERDICTS)
            result.require(
                not unknown,
                "**Veredicto (calidad):** «"
                + ", ".join(unknown)
                + "» no es aceptable|con hallazgos|bloqueante",
            )
            result.require(
                quality[-1] == "aceptable",
                "AUDIT coincide con **Veredicto (calidad):** "
                + quality[-1]
                + ": un hallazgo se corrige con un delta dentro del presupuesto "
                "y se reaudita; `bloqueante` no cabe en un delta y reabre la "
                "conciliación. Solo `aceptable` cierra (B-38)",
            )

    if audit and has_coincide:
        result.require(bool(tasks), "AUDIT coincide sin lista principal")
        for ca in ca_ids:
            result.require(
                bool(re.search(rf"\|\s*{re.escape(ca)}\s*\|.*?\|\s*cumple\s*\|", audit, re.I)),
                f"AUDIT coincide no demuestra {ca}=cumple",
            )
        result.require("### Ledger de evidencia" in audit, "AUDIT coincide sin ledger de evidencia")
        result.require(
            bool(SENSITIVITY_RE.search(audit)),
            "AUDIT coincide sin columna Sensibilidad en el ledger: no demuestra que el test pueda fallar",
        )
        if SENSITIVITY_RE.search(audit):
            for row in ledger_rows(audit):
                result.require(
                    bool(sensitivity_cell(row, audit)),
                    f"ledger con sensibilidad vacía: {row.strip()[:80]}",
                )
                result.require(
                    not NO_DEMOSTRADA_RE.search(row),
                    f"ledger declara sensibilidad no demostrada: {row.strip()[:80]}",
                )
        result.require(bool(TRACE_RE.search(audit)), "AUDIT coincide sin **Trazabilidad:** CA → T → E")
        result.require(bool(re.search(r"\bE-\d+\b", audit)), "AUDIT coincide sin evidencia E-NN")

        # P6: la traza tiene que ser cierta. Hoy solo se exige que el campo
        # exista, así que `CA-01 → T9 → … → E-77` pasaba con T9 y E-77
        # inexistentes: la trazabilidad era decorativa.
        trace_match = TRACE_RE.search(audit)
        if trace_match:
            id_sets = {
                "CA": set(ca_ids),
                "T": set(task_bodies),
                "E": {row_id for row_id in re.findall(r"\bE-\d+\b", "\n".join(ledger_rows(audit)))},
                "S": set(decision_ids),
            }
            cited = {
                "CA": re.findall(r"\bCA-\d+\b", trace_match.group(1)),
                "T": re.findall(r"\b(?:D\d+-)?T\d+\b", trace_match.group(1)),
                "E": re.findall(r"\bE-\d+\b", trace_match.group(1)),
                "S": re.findall(r"\bS-\d+\b", trace_match.group(1)),
            }
            for kind, items in cited.items():
                missing = sorted({item for item in items if item not in id_sets[kind]})
                if kind == "T":
                    where = "TAREAS.md"
                elif kind in ("CA", "S"):
                    where = "CONCILIACION.md"
                else:
                    where = "el ledger de esta pasada"
                result.require(
                    not missing,
                    "la traza nombra "
                    + ", ".join(missing)
                    + f", que no existe(n) en {where}",
                )
            # Una traza que no nombra nada no traza: es prosa con una flecha.
            result.require(
                bool(cited["CA"] and cited["T"] and cited["E"]),
                "**Trazabilidad:** no nombra CA, T y E a la vez: no demuestra la cadena",
            )

        # B-11: la suite de referencia la declara el humano y el cierre la
        # ejecuta. Sin declararla, `### Verificación global` es narrativa y nadie
        # sabe qué se corrió; declararla y no registrarla deja un comando
        # prometido que nunca se ejecutó.
        suites = reference_suites(conciliation)
        result.require(
            suites is not None,
            "CONCILIACION.md no declara **Suites de referencia:** "
            "(usar `ninguna` con **Motivo de la suite:** si no aplica)",
        )
        for command in suites or []:
            result.require(
                command in ledger_commands(audit),
                "suites de referencia: "
                + repr(command)
                + " no tiene fila E-NN en el ledger que demuestre que se ejecutó",
            )

    # Riesgo → evidencia y presupuesto → deltas. Son gates cruzados: el riesgo
    # declarado en la conciliación decide qué fondo exige el ledger, y el delta
    # permitido decide cuándo el cierre está bajando el criterio.
    budget_match = BUDGET_RE.search(conciliation)
    measured_budget = (
        int(budget_match.group(1)) if budget_match
        else DELTA_BUDGET_BY_RISK[declared_risk.group(1).lower()]
        if declared_risk
        else 2
    )
    deltas = len(delta_ids(audit))
    risk = declared_risk.group(1).lower() if declared_risk else ""
    # El auditor puede **subir** el riesgo en la pasada; bajarlo reabre la
    # conciliación. Si la subida no cambia lo que el cierre exige, la frase
    # del contrato es decorativa: una etapa declarada `bajo` con una pasada
    # `alto` cerraba sin mutante ni firma del árbol. El riesgo efectivo es el
    # mayor de los dos; el presupuesto de deltas sigue siendo el que la
    # conciliación derivó, porque es una decisión del corte, no de la pasada.
    audited = AUDITED_RISK_RE.findall(audit)
    effective_risk = risk
    if risk and audited:
        last = audited[-1].lower()
        if RISK_RANK[last] > RISK_RANK[risk]:
            effective_risk = last
    if budget_match and risk:
        derived = DELTA_BUDGET_BY_RISK[risk]
        result.require(
            int(budget_match.group(1)) <= derived
            or BUDGET_REASON_RE.search(conciliation) is not None,
            f"**Presupuesto de deltas:** {budget_match.group(1)} con riesgo {risk} "
            f"supera el derivado ({derived}) sin **Motivo del presupuesto:**",
        )
    for gap in risk_evidence_gaps(effective_risk, audit):
        result.require(False, gap)
    if crosses_risk_gate(audit, deltas, measured_budget):
        result.require(
            (BUDGET_REASON_RE.search(conciliation) or BUDGET_REASON_RE.search(audit))
            is not None,
            f"cierre con el criterio rebajado (Cruza riesgo / {deltas} delta(s) "
            f"con presupuesto {measured_budget}) sin **Motivo del presupuesto:** escrito "
            "en la conciliación o la pasada",
        )

    # El árbol que se compara es el de la **última pasada escrita**, no el de
    # la última `coincide`: un `no coincide` también auditó un árbol, y
    # quedarse con la `coincide` anterior comparaba el árbol actual con una
    # pasada vieja. El ejemplo real: pasadas 1-3 y una pasada 4 que abre un
    # delta; el registro de la 4 se medía contra el snapshot de la 2 y el
    # ejecutor no podía anclar el cambio a la pasada vigente.
    authoritative = authoritative_pass(passes)
    recorded = recorded_snapshot(passes, authoritative)
    recorded_pass = (
        pass_label(PASS_HEADER_RE.findall(audit), authoritative, len(passes))
        if authoritative is not None
        else ""
    )

    # El snapshot y el riesgo se exigen a la pasada que **cierra**, no a todas
    # las `coincide` de la historia. Una etapa con dos cierres (uno `parcial
    # coincide` y su cierre) conserva en el archivo la primera pasada, que no
    # declaraba snapshot porque el contrato aún no lo pedía; volver a exigírselo
    # bloqueaba el cierre para siempre igual que el mutante viejo. La última
    # `coincide` es la que fija el árbol y la que se compara con `--repo`.
    for body in coincide_passes[-1:]:
        valid_snapshots = [
            value
            for value in (snapshot_value(item) for item in SNAPSHOT_RE.findall(body))
            if value
        ]
        result.require(
            bool(valid_snapshots),
            "AUDIT coincide sin **Snapshot:** head=… tree=… dirty=… exclude=…",
        )
        audited_risk = AUDITED_RISK_RE.findall(body)
        result.require(bool(audited_risk), "AUDIT coincide sin **Riesgo auditado:**")
        if declared_risk and audited_risk:
            declared = declared_risk.group(1).lower()
            audited = audited_risk[-1].lower()
            result.require(
                RISK_RANK[audited] >= RISK_RANK[declared],
                f"AUDIT rebaja el riesgo: declarado {declared}, auditado {audited}",
            )
        if args.repo is not None and recorded is not None and body is coincide_passes[-1]:
            # La aprobación es un archivo humano del repositorio, no código: se
            # excluye del snapshot para que firmar no invalide la pasada que firma.
            excludes = parse_excludes(recorded) + (DEFAULT_APPROVALS,)
            try:
                current = identity(args.repo, excludes)
            except SnapshotError as error:
                result.warnings.append(f"no se pudo verificar el snapshot: {error}")
            else:
                same_tree_now = same_identity(recorded, current)
                result.require(
                    same_tree_now,
                    f"{recorded_pass}: {snapshot_mismatch(recorded, current)}",
                )
                if same_tree_now and not declares_approvals(recorded):
                    result.warnings.append(
                        f"el snapshot grabado no excluye {DEFAULT_APPROVALS}, que el "
                        "validador excluye siempre. El árbol auditado es el mismo, así que "
                        "la pasada vale; vuelve a tomar el snapshot la próxima vez: "
                        f"`snapshot.py <repo> --exclude <feature-root> --exclude {DEFAULT_APPROVALS}`"
                    )
                # B2/S66: la persona firma el baseline al cerrar la
                # conciliación. Esa firma es obligatoria siempre; la del árbol
                # solo cuando el riesgo la justifica. En `riesgo bajo` pedir
                # las dos es el segundo stop que este cambio elimina.
                result.require(
                    checkpoint_plan(args.repo, stage, baseline_of(stage)),
                    f"falta la firma de plan (base=) de la etapa {stage.name} en "
                    f"{DEFAULT_APPROVALS}: la persona firma el baseline al cerrar la "
                    "conciliación; `approvals.py <repo> --suggest "
                    f"{stage.name} --plan` imprime el bloque",
                )
                # `recorded` vacío ya lo bloquea la coincidencia del snapshot:
                # no se pide una firma de árbol sobre una pasada que no existe.
                if effective_risk != "bajo" and recorded is not None:
                    result.require(
                        checkpoint_approval(args.repo, stage, recorded),
                        f"ninguna aprobación humana en {DEFAULT_APPROVALS} cubre la etapa "
                        f"{stage.name} en el snapshot auditado (riesgo {effective_risk}: la firma de "
                        "plan no sustituye la del árbol); una firma textual la escribe el "
                        "agente; ese archivo lo edita la persona",
                    )
            # B-27: el alcance se comprueba en el diff. Un archivo que ninguna tarea
            # declara es superficie nueva y abre necesita-decision.
            try:
                # El alcance de la etapa son todas sus listas: la principal y
                # los deltas. Sin los deltas, el archivo que el delta produjo
                # sería alcance nuevo y la etapa no cerraría nunca.
                declared = declared_in(stage)
                # La base es el commit que abrió la etapa, no `HEAD`: quien
                # commitea su trabajo deja `git diff HEAD` vacío y el gate
                # aprobaría cualquier archivo (B-27).
                root = repo_root(args.repo.resolve())
                if stage_base(root, stage) is None:
                    result.warnings.append(
                        "la etapa no está commiteada: el alcance solo ve lo que "
                        "sigue sin commitear, no lo que ya se commiteó"
                    )
                base = snapshot_head(recorded, root, stage)
                touched = touched_files(root, base, (stage, DEFAULT_APPROVALS))
            except (ScopeError, SnapshotError) as error:
                result.warnings.append(f"no se pudo comprobar el alcance del diff: {error}")
            else:
                undeclared = compare(declared, touched)["undeclared"]
                try:
                    foreign = attribute(root, base, stage, undeclared)
                except ScopeError:
                    foreign = {}
                for path in undeclared:
                    if path in foreign:
                        source = foreign[path]
                        result.warnings.append(
                            f"{path} lo cambió {source['commit']} «{source['subject']}», otra "
                            f"etapa; no es alcance de {stage.name}"
                        )
                        continue
                    result.require(
                        False,
                        f"{path} cambió y ninguna tarea declara `**Archivos:**` con esa ruta: "
                        "es alcance nuevo, reabre la conciliación (B-27)",
                    )
    if (
        args.repo is not None
        and last_verdict
        and last_verdict != "coincide"
        and recorded is None
    ):
        result.warnings.append(
            "la última pasada no coincide y no declara **Snapshot:**; no hay "
            "árbol que comparar con el actual"
        )

    index = read(stage.parent / "README.md")
    if index:
        estado = stage_index_estado(index, stage.name)
        if estado is not None:
            result.require(
                "cerrada" not in estado.lower() or has_coincide,
                "índice marca etapa cerrada sin AUDIT.md con veredicto coincide",
            )
    return finish(result)


def finish(result: Result) -> int:
    for text in result.warnings:
        print(f"WARN: {text}")
    for text in result.errors:
        print(f"ERROR: {text}")
    if not result.errors:
        print("OK: contrato estructural válido")
    return 1 if result.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
