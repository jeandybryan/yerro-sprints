#!/usr/bin/env python3
"""Devuelve la única transición válida de un árbol de feature por etapas.

Uso: next_step.py <feature-root> [--stage NN-slug] [--json] [--all] [--check]
     next_step.py <feature-root> --reconcile

Solo lee. No escribe archivos, no consume tokens y no decide por el agente:
lee el estado desde el índice y los artefactos de cada etapa y devuelve el
siguiente paso que el contrato permite.

Estados públicos: trabajando | verificando | declarada-cerrada | necesita-decision.

Salida: 0 cuando reporta el estado; 1 cuando el árbol no se puede leer.
Con --check, 1 cuando el estado es necesita-decision (uso en CI).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from tasks import pending as pending_tasks

sys.path.insert(0, str(Path(__file__).resolve().parent))
# B-56: el corte de celda vive en un solo lugar. Otras cuatro funciones de este
# paquete leían tablas partiendo por `|` crudo y no veían el `\|` que
# `evidence.py` escribe; un comando con alternancia llegaba mutilado.
from evidence import split_cells # noqa: E402

TRABAJANDO = "trabajando"
VERIFICANDO = "verificando"
DECLARADA_CERRADA = "declarada-cerrada"
DECISION = "necesita-decision"

CONCILIACION_ABIERTA = ("borrador-corte", "abierta")
ETAPA_ACTIVA = ("conciliando", "implementando", "auditando")
# El `**Estado:**` de `TAREAS.md` es un valor público cerrado. Un valor fuera de
# esta lista no es "un estado nuevo": el router no supo leerlo y lo trataba como
# pendiente, así que la etapa saltaba a `audit-stage` con tareas sin marcar.
# Pasó escribiendo `implementada` en vez de `implementando` en una etapa real.
TAREAS_ESTADOS = ("pendiente", "en curso", "implementando", "implementada", "auditada")
ETAPA_ELEGIBLE = ("borrador", "lista")

INDEX_COLUMNS = ("Carpeta", "Conciliación", "Estado", "Tareas", "Auditoría")
STATE_RE = re.compile(r"\*\*Estado:\*\*\s*([^\n]+)", re.I)
VERDICT_RE = re.compile(r"\*\*Veredicto:\*\*\s*(.+?)\s*$", re.I | re.M)
# Una pasada puede reabrir la conciliación: declara `**Reapertura:** <motivo>` y
# su veredicto es `no coincide` porque la conformidad que registró otra pasada
# pertenecía a otro árbol. Esa pasada no pide un delta: pide re-conciliar.
REOPENING_RE = re.compile(r"\*\*Reapertura:\*\*\s*([^\n]+)", re.I)
PASS_RE = re.compile(
    r"^##\s+Pasada\b.*?$(.*?)(?=^##\s+Pasada\b|\Z)", re.M | re.S | re.I
)
PASS_NUMBER_RE = re.compile(r"^##\s+Pasada\s+(\d+)", re.M | re.I)
CIERRA_RE = re.compile(r"\*\*Cierra:\*\*\s*([^\n]+)", re.I)
# Una pasada que cierra declara los deltas que auditó (`**Deltas:** D1, D2`).
# Es la evidencia del delta, no la prosa: la palabra «deltas» aparece en un
# informe sin declarar ninguno.
DELTA_IDS_RE = re.compile(r"^\s*\*\*Deltas:\*\*\s*(.+?)\s*$", re.M | re.I)
DELTA_RE = re.compile(r"^TAREAS-delta-(\d{2,})\.md$")
DELTA_BUDGET_RE = re.compile(r"\*\*Presupuesto de deltas:\*\*\s*(\d+)", re.I)
RISK_RE = re.compile(r"\*\*Riesgo:\*\*\s*(bajo|medio|alto)\b", re.I)
# El presupuesto se deriva del riesgo. Un valor distinto escrito en la
# conciliación solo vale con `**Motivo del presupuesto:**`: si el motivo falta,
# gana el derivado y por eso el script calcula el mismo número que el validador.
DELTA_BUDGET_BY_RISK = {"bajo": 2, "medio": 1, "alto": 1}
# Sin riesgo declarado no se inventa uno: se conserva el presupuesto histórico.
# La derivación solo aplica cuando la conciliación fija el riesgo.
DEFAULT_DELTA_BUDGET = 2
BUDGET_REASON_RE = re.compile(r"\*\*Motivo del presupuesto:\*\*\s*\S", re.I)
FOLDER_RE = re.compile(r"\]\(([^)/]+)/")

class FeatureError(Exception):
    """El árbol de feature no se puede interpretar."""

def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""

def cell_values(line: str) -> list[str]:
    return split_cells(line)

def section(text: str, heading: str) -> str:
    """Cuerpo de una sección de nivel 2, sin incluir el encabezado."""
    match = re.search(
        rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s+|\Z)", text, re.M | re.S | re.I
    )
    return match.group(1) if match else ""

def bullets(body: str) -> list[str]:
    """Entradas con contenido de una sección de lista, ignorando 'Ninguna'."""
    items = []
    for line in body.splitlines():
        match = re.match(r"^\s*[-*]\s+(.*\S)\s*$", line)
        if not match:
            continue
        value = match.group(1).strip()
        if value.strip("`_. ").lower() in {"ninguna", "ninguno", "ningunas", "ningunos", "n/a"}:
            continue
        items.append(value)
    return items

def parse_state(text: str) -> str | None:
    match = STATE_RE.search(text)
    return match.group(1).strip().strip("*` ") if match else None

def normalize(value: str | None) -> str:
    return (value or "").strip().strip("*` ").lower()

def parse_index(index: str) -> tuple[list[dict[str, str]], dict[str, dict[str, str]]]:
    """Filas del índice por carpeta, y el bloque Ciclo activo."""
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for line in index.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = cell_values(line)
        if header is None:
            if all(column in cells for column in INDEX_COLUMNS):
                header = cells
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        if header and len(cells) < len(header):
            cells += [""] * (len(header) - len(cells))
        rows.append(dict(zip(header, cells)))

    by_folder: dict[str, dict[str, str]] = {}
    for row in rows:
        folder = FOLDER_RE.search(row.get("Carpeta", ""))
        if folder:
            by_folder[folder.group(1)] = row
    return rows, by_folder

def active_goal(index: str) -> list[str]:
    body = section(index, "Ciclo activo")
    match = re.search(r"\*\*Etapas comprometidas:\*\*\s*([^\n]+)", body, re.I)
    if not match:
        return []
    text = match.group(1)
    return [name for name in re.findall(r"\b\d{2}-[a-z0-9][a-z0-9-]*", text, re.I)]

def audit_passes(audit: str) -> list[str]:
    """El `AUDIT.md` pasada por pasada, en orden.

    Sin encabezados `## Pasada`, el documento entero es una sola pasada: es la
    forma que usan las fixtures cortas y la de un `AUDIT.md` de una sola pasada.
    """
    found = PASS_RE.findall(audit)
    return found or ([audit] if audit else [])

def pass_verdict(body: str) -> str | None:
    verdicts = [item.strip().lower() for item in VERDICT_RE.findall(body)]
    return verdicts[-1] if verdicts else None

def audit_verdict(audit: str) -> str | None:
    """El veredicto de la última pasada: a qué árbol se le aplica."""
    passes = audit_passes(audit)
    return pass_verdict(passes[-1]) if passes else None

def reopening_reason(audit: str) -> str | None:
    """El motivo si la última pasada reabre la conciliación, o `None`.

    Una reapertura no es un delta: la pasada dice que el árbol que se auditó
    dejó de ser el árbol actual, así que el veredicto `coincide` no se hereda y
    el siguiente paso es re-conciliar. El router no la confunde con un fallo de
    implementación —que pediría `audit-stage` y un delta— ni la cuenta contra el
    presupuesto de deltas.
    """
    passes = audit_passes(audit)
    if not passes:
        return None
    # La marca solo cuenta si la pasada NO cierra: una pasada que declara
    # `coincide` y cita la reapertura que resolvió no reabre nada.
    if pass_verdict(passes[-1]) != "no coincide":
        return None
    match = REOPENING_RE.search(passes[-1])
    return match.group(1).strip() if match else None

def failed_pass(audit: str) -> bool:
    """¿Hay una pasada `no coincide` que no sea una reapertura?

    Un delta se justifica con un fallo, no con una reapertura: lo que la
    reapertura pide es un baseline nuevo, y escribir un delta encima del viejo
    sería corregir contra un criterio que ya se movió.
    """
    return any(
        pass_verdict(body) == "no coincide" and reopening_reason(body) is None
        for body in audit_passes(audit)
    )

def declared_deltas(audit: str) -> list[str]:
    """Los deltas que declaran las pasadas del `AUDIT.md`, por su ID (`D1`).

    Un delta queda justificado por una pasada que lo abrió con `no coincide` o
    por la pasada que lo cerró declarándolo: un delta de verificación no tiene
    por qué fabricar un hueco para existir.
    """
    found: list[str] = []
    for body in audit_passes(audit):
        match = DELTA_IDS_RE.search(body)
        if not match:
            continue
        for item in re.split(r"[,\s]+", match.group(1)):
            if re.fullmatch(r"D\d+", item.strip(), re.I):
                found.append(item.strip().upper())
    return found

def justified_delta(audit: str) -> bool:
    """¿Alguna pasada justifica que exista un delta?

    Lo justifica una pasada `no coincide` que no sea reapertura —abre un hueco
    del baseline— o una pasada que cierra declarando en `**Deltas:**` los que
    auditó: esa pasada dice a qué archivos aplica su conformidad, y su ledger
    los mide. Lo que no lo justifica es un delta que ninguna pasada nombra;
    `delta-huerfano/02` es el cierre que no declara ninguno.
    """
    return failed_pass(audit) or bool(declared_deltas(audit))

def delta_files(stage: Path) -> list[Path]:
    return sorted(
        (path for path in stage.glob("TAREAS-delta-*.md") if DELTA_RE.match(path.name)),
        key=lambda path: int(DELTA_RE.match(path.name).group(1)),
    )

def closes_pass(text: str) -> int | None:
    """Número de la pasada que el delta dice cerrar (`**Cierra:** … pasada N`)."""
    match = CIERRA_RE.search(text)
    if not match:
        return None
    number = re.search(r"pasada\s+(\d+)", match.group(1), re.I)
    return int(number.group(1)) if number else None

def spent_deltas(deltas: list[Path], audit: str) -> list[Path]:
    """Deltas que ya consumieron presupuesto: implementados y reauditados.

    Un delta `pendiente` o `en curso` todavía no gastó nada: abrirlo es el
    primer paso del flujo que el presupuesto acota, no el último. Tampoco lo
    gastó un delta `implementada` que aún no tiene una pasada posterior: el
    siguiente paso es reauditarlo, no detenerse. Contar el archivo en cuanto
    existe hacía inutilizable el derivado `medio → 1` y `alto → 1`: el único
    delta permitido bloqueaba el ciclo antes de poder implementarse o
    reauditarse. Se cuenta como gastado el que una pasada nombra en
    `**Deltas:**` —la evidencia del delta es la pasada, no el campo que
    escribe el agente— o el que está `implementada`/`auditada` y ya tiene una
    pasada posterior a la que declara cerrar.
    """
    declared = set(declared_deltas(audit))
    numbers = [int(item) for item in PASS_NUMBER_RE.findall(audit)]
    latest = max(numbers) if numbers else 0
    spent: list[Path] = []
    for path in deltas:
        text = read(path)
        state = normalize(parse_state(text))
        delta_id = f"D{int(DELTA_RE.match(path.name).group(1))}"
        closes = closes_pass(text)
        reaudited = closes is not None and latest > closes
        if delta_id in declared or (state in ("implementada", "auditada") and reaudited):
            spent.append(path)
    return spent

def analyze_stage(feature_root: Path, name: str, row: dict[str, str] | None) -> dict:
    """Estado de una etapa según sus artefactos, no según lo que diga el agente."""
    stage = feature_root / name
    conciliation = read(stage / "CONCILIACION.md")
    tasks = read(stage / "TAREAS.md")
    audit = read(stage / "AUDIT.md")
    deltas = delta_files(stage)

    conc_state = normalize(parse_state(conciliation))
    stage_state = normalize((row or {}).get("Estado"))
    tasks_state = normalize(parse_state(tasks))
    verdict = audit_verdict(audit)
    reopened = reopening_reason(audit)
    open_questions = bullets(section(conciliation, "Preguntas abiertas"))
    blockers: list[dict[str, str]] = []

    def block(code: str, message: str, resolution: str) -> None:
        blockers.append({"codigo": code, "mensaje": message, "resolucion": resolution})

    if not conciliation:
        block("CONCILIACION_AUSENTE", "la etapa no tiene CONCILIACION.md", "crear la etapa o corregir el índice")
    elif conc_state in CONCILIACION_ABIERTA and open_questions:
        block(
            "PREGUNTAS_ABIERTAS",
            f"{len(open_questions)} pregunta(s) abierta(s): {open_questions[0]}",
            "conciliate-stage: resolver o diferir a una etapa nombrada",
        )
    elif conc_state and conc_state not in CONCILIACION_ABIERTA + ("cerrada",):
        block("CONCILIACION_INVALIDA", f"estado de conciliación desconocido: {conc_state}", "corregir CONCILIACION.md")

    if deltas and not justified_delta(audit):
        block(
            "DELTA_SIN_AUDIT",
            f"hay {len(deltas)} delta(s) que ninguna pasada justifica: ni un "
            "`no coincide` los abrió ni la pasada que cierra los declara en `**Deltas:**`",
            "audit-stage: reauditar y declarar en la pasada los deltas que audita, "
            "o retirar el delta si ningún criterio lo justifica",
        )

    budget_match = DELTA_BUDGET_RE.search(conciliation)
    risk = RISK_RE.search(conciliation)
    derived = DELTA_BUDGET_BY_RISK[risk.group(1).lower()] if risk else DEFAULT_DELTA_BUDGET
    declared = int(budget_match.group(1)) if budget_match else derived
    # Sobrescribir el derivado no amplía nada por sí solo: sin el motivo escrito,
    # gana el valor derivado del riesgo.
    justified = BUDGET_REASON_RE.search(conciliation) is not None
    budget = declared if declared <= derived or justified else derived
    spent = spent_deltas(deltas, audit)
    if len(deltas) > budget:
        block(
            "PRESUPUESTO_DE_DELTAS_AGOTADO",
            f"{len(deltas)} delta(s) con presupuesto {budget}: la corrección dejó de estar acotada",
            "reabrir la conciliación, aceptar el riesgo residual con owner, o detener la etapa",
        )
    elif verdict == "no coincide" and len(spent) >= budget and not reopened:
        block(
            "PRESUPUESTO_DE_DELTAS_AGOTADO",
            f"{len(spent)} delta(s) usados de {budget} y la auditoría sigue en no coincide",
            "reabrir la conciliación o detener la etapa; no escribir otro delta",
        )

    if stage_state == "bloqueada":
        causes = bullets(section(conciliation, "Bloqueos"))
        block(
            "ETAPA_BLOQUEADA",
            "la etapa está bloqueada" + (f": {causes[0]}" if causes else " sin causa escrita"),
            "registrar desbloqueador y evidencia requerida, o desbloquear con decisión del usuario",
        )
    if stage_state == "cerrada" and verdict != "coincide":
        block(
            "INDICE_CERRADO_SIN_COINCIDE",
            "el índice marca la etapa cerrada sin una pasada de auditoría con veredicto coincide",
            "audit-stage: reauditar; no corregir el índice para que el gate pase",
        )
    if verdict == "coincide" and stage_state != "cerrada":
        block(
            "COINCIDE_SIN_CIERRE",
            "la última auditoría coincide pero el índice no marca la etapa cerrada",
            "cerrar la etapa en el índice con la pasada que lo demuestra",
        )

    if tasks and tasks_state and tasks_state not in TAREAS_ESTADOS:
        block(
            "TAREAS_ESTADO_DESCONOCIDO",
            f"TAREAS.md declara un estado que el contrato no conoce: {tasks_state}",
            "corregir **Estado:** de TAREAS.md a " + " | ".join(TAREAS_ESTADOS),
        )

    if conc_state == "cerrada" and tasks and not re.search(r"\*\*Principal:\*\*\s*sí", tasks, re.I):
        block("TAREA_NO_PRINCIPAL", "TAREAS.md no declara Principal: sí", "corregir la lista principal")

    dependency = (row or {}).get("Depende de", "—")
    depends_on = "" if normalize(dependency) in ("—", "-", "", "ninguna") else dependency

    delta_state = normalize(parse_state(read(deltas[-1]))) if deltas else ""
    if blockers:
        state, skill = DECISION, None
    elif not conciliation or conc_state in CONCILIACION_ABIERTA:
        state, skill = TRABAJANDO, "conciliate-stage"
    elif reopened:
        # La pasada reabrió la conciliación: el baseline se movió y lo que toca
        # es re-conciliar, no implementar un delta sobre el criterio viejo.
        state, skill = TRABAJANDO, "conciliate-stage"
    elif not tasks:
        state, skill = TRABAJANDO, "generate-stage-tasks"
    elif deltas and delta_state in ("", "pendiente", "en curso"):
        state, skill = TRABAJANDO, "implement-stage"
    elif deltas and delta_state in ("implementada", "auditada") and stage_state != "cerrada":
        # Con el índice en `cerrada` y la última pasada en `coincide`, el cierre
        # ya ocurrió: reauditar un árbol sin cambios no es el siguiente paso. Si
        # un delta no estaba auditado, la pasada no coincide o el índice no está
        # cerrado, así que el gate no se rebaja: se deja de pedir trabajo hecho.
        state, skill = VERIFICANDO, "audit-stage"
    elif tasks_state in ("", "pendiente", "en curso") and stage_state == "auditando":
        state, skill = VERIFICANDO, "audit-stage"
    elif tasks_state in ("", "pendiente", "en curso"):
        state, skill = TRABAJANDO, "implement-stage"
    elif tasks_state in ("implementada", "auditada"):
        if verdict == "coincide":
            state, skill = DECLARADA_CERRADA, None
        else:
            state, skill = VERIFICANDO, "audit-stage"
    else:
        state, skill = VERIFICANDO, "audit-stage"

    risk_match = RISK_RE.search(conciliation)
    risk = risk_match.group(1).lower() if risk_match else "ausente"
    return {
        "etapa": name,
        "estados": {
            "conciliacion": conc_state or "ausente",
            "etapa": stage_state or "ausente",
            "tareas": tasks_state or "ausente",
            "auditoria": verdict or "ausente",
        },
        "reabierta": reopened,
        "state": state,
        "siguiente": skill,
        "blockers": blockers,
        "preguntas_abiertas": open_questions,
        "deltas": [path.name for path in deltas],
        "presupuesto_deltas": budget,
        "riesgo": risk,
        "depende_de": depends_on,
    }

def select_stage(by_folder: dict[str, dict[str, str]], index: str, requested: str | None) -> str | None:
    if requested:
        return requested
    if not by_folder:
        return None

    def state_of(name: str) -> str:
        return normalize(by_folder.get(name, {}).get("Estado"))

    active = [name for name in by_folder if state_of(name) in ETAPA_ACTIVA]
    if len(active) == 1:
        return active[0]
    if len(active) > 1:
        return sorted(active)[0]

    committed = active_goal(index)
    for name in committed:
        if name in by_folder and state_of(name) in ETAPA_ELEGIBLE:
            return name

    eligible = sorted(
        (name for name in by_folder if state_of(name) in ETAPA_ELEGIBLE),
    )
    if eligible:
        return eligible[0]
    return sorted(by_folder)[-1]

def analyze(feature_root: Path, requested: str | None = None) -> dict:
    index = read(feature_root / "README.md")
    if not index:
        raise FeatureError(f"no hay README.md de índice en {feature_root}")
    _, by_folder = parse_index(index)
    if not by_folder:
        raise FeatureError("el índice no tiene una tabla de etapas con columna Carpeta")
    name = select_stage(by_folder, index, requested)
    if name is None:
        raise FeatureError("el índice no declara etapas")

    multiple = [n for n in by_folder if normalize(by_folder[n].get("Estado")) in ETAPA_ACTIVA]
    result = analyze_stage(feature_root, name, by_folder.get(name))
    for dependency in re.findall(r"\b\d{2}-[a-z0-9][a-z0-9-]*", result["depende_de"], re.I):
        if dependency not in by_folder or dependency == name:
            continue
        if normalize(by_folder[dependency].get("Estado")) != "cerrada":
            result["blockers"].append(
                {
                    "codigo": "DEPENDENCIA_ABIERTA",
                    "mensaje": f"depende de {dependency}, que no está cerrada",
                    "resolucion": "cerrar la dependencia o registrar una excepción justificada en CONCILIACION.md",
                }
            )
            result["state"], result["siguiente"] = DECISION, None
    if len(multiple) > 1 and requested is None:
        result["blockers"].append(
            {
                "codigo": "VARIAS_ETAPAS_ACTIVAS",
                "mensaje": f"{len(multiple)} etapas activas a la vez: {', '.join(sorted(multiple))}",
                "resolucion": (
                    "dejar una en implementando/auditando por línea funcional, o "
                    "elegir la etapa con --stage; la razón escrita en el índice "
                    "no sustituye la elección"
                ),
            }
        )
        result["state"], result["siguiente"] = DECISION, None
    result["feature_root"] = str(feature_root)
    result["etapas"] = {
        other: {
            "conciliacion": normalize(by_folder[other].get("Conciliación")) or "ausente",
            "etapa": normalize(by_folder[other].get("Estado")) or "ausente",
            "seleccionada": other == name,
        }
        for other in sorted(by_folder)
    }
    return result

def render_text(result: dict, all_stages: bool) -> str:
    lines = [
        f"Etapa: {result['etapa']}",
        "Estado: " + " · ".join(f"{key}={value}" for key, value in result["estados"].items()),
        f"Siguiente: {result['siguiente']}" if result["siguiente"] else "Siguiente: ninguno",
        f"Resultado: {result['state']}",
    ]
    if result["blockers"]:
        lines.append("Bloqueos:")
        lines.extend(f"  - [{item['codigo']}] {item['mensaje']} → {item['resolucion']}" for item in result["blockers"])
    lines.append(f"Riesgo: {result['riesgo']} · Deltas: {len(result['deltas'])}/{result['presupuesto_deltas']}")
    if result["deltas"]:
        lines.append("Deltas: " + ", ".join(result["deltas"]))
    if result.get("reabierta"):
        lines.append(
            f"Reapertura: {result['reabierta']} → re-conciliar; no se abre delta "
            "contra un baseline que se movió"
        )
    if all_stages:
        lines.append("Otras etapas:")
        lines.extend(
            f"  - {name}: conciliación={value['conciliacion']}, etapa={value['etapa']}"
            for name, value in result["etapas"].items()
            if not value.get("seleccionada")
        )
    return "\n".join(lines)

RECONCILE_TASKS = 10
RECONCILE_COMMITS = 5


def stage_commits(stage: Path, limit: int = RECONCILE_COMMITS) -> list[str] | None:
    """Los últimos commits que tocan la etapa, o None si no hay repositorio."""
    try:
        done = subprocess.run(
            ["git", "-C", str(stage), "log", "--oneline", f"-n{limit}", "--", "."],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return [line for line in done.stdout.splitlines() if line.strip()]


def render_reconcile(result: dict, tasks_info: dict, commits: list[str] | None, has_tasks: bool) -> str:
    """Qué falta y qué se hizo, para un agente que perdió el contexto (P21).

    Reutiliza el texto del router y la proyección de `tasks.py`: un segundo
    veredicto del estado sería un segundo contrato.
    """
    lines = render_text(result, all_stages=False).splitlines()
    pendientes = tasks_info["pendientes"]
    if not has_tasks:
        lines.append("Pendientes: sin TAREAS.md todavía")
    elif pendientes:
        lines.append(f"Pendientes: {len(pendientes)} de {tasks_info['total']}")
        shown = pendientes[:RECONCILE_TASKS]
        lines.extend(f" - {item['id']}: {item['titulo']}" for item in shown)
        if len(pendientes) > len(shown):
            lines.append(f" - … y {len(pendientes) - len(shown)} más")
    else:
        lines.append(f"Pendientes: ninguno ({tasks_info['hechas']} hecha(s))")
    for item in tasks_info["incoherencias"]:
        lines.append(
            f"INCOHERENCIA: {item['archivo']} declara **Estado:** {item['estado']} "
            f"y deja sin marcar {', '.join(item['sin_marcar'])}"
        )
    lines.append("Commits: " + ("sin repositorio git" if commits is None else str(len(commits))))
    lines.extend(f" - {line}" for line in commits or [])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("feature_root", type=Path)
    parser.add_argument("--stage", help="etapa a analizar (por defecto, la activa o la primera elegible)")
    parser.add_argument("--json", action="store_true", help="salida legible por máquina")
    parser.add_argument("--all", action="store_true", help="listar también las demás etapas")
    parser.add_argument("--check", action="store_true", help="salir con 1 si el estado es necesita-decision")
    parser.add_argument("--reconcile", action="store_true", help="resumen tras compactación: qué falta y qué commits tocaron la etapa")
    args = parser.parse_args(argv)
    if args.reconcile and (args.json or args.all):
        print(
            "ERROR: --reconcile imprime texto para releer el estado; no combina con --json ni --all",
            file=sys.stderr,
        )
        return 2

    try:
        result = analyze(args.feature_root.resolve(), args.stage)
    except FeatureError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    if args.reconcile:
        stage = args.feature_root.resolve() / result["etapa"]
        print(
            render_reconcile(
                result,
                pending_tasks(stage),
                stage_commits(stage),
                (stage / "TAREAS.md").exists(),
            )
        )
    elif args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_text(result, args.all))
    return 1 if args.check and result["state"] == DECISION else 0

if __name__ == "__main__":
    raise SystemExit(main())
