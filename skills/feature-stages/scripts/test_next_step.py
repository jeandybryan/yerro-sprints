#!/usr/bin/env python3
"""Prueba el contrato ejecutable: transición única y salud del árbol.

Uso: test_next_step.py

Recorre las fixtures de `evals/fixtures/` y afirma, para cada estado de los
artefactos, el estado público, la skill siguiente y los códigos de bloqueo.
También ejecuta `doctor.py` como subproceso: debe aceptar el árbol sano y
reportar cada regla estructural violada en `doctor-estructural/`, `huerfana/`
e `indice-sin-tabla/`. Solo stdlib; no consume tokens.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / "evals" / "fixtures"
sys.path.insert(0, str(HERE))

import next_step # noqa: E402
from next_step import DECISION, DECLARADA_CERRADA, TRABAJANDO, VERIFICANDO, FeatureError, analyze  # noqa: E402
import validate_stage  # noqa: E402

errors: list[str] = []
checked = 0

# B-56: `command_column` vive en evidence.py y es el dueño del corte de celda.
import evidence # noqa: E402


CASES = [
    # fixture, etapa, estado esperado, skill esperada, códigos de bloqueo esperados
    ("transiciones", "01-corte", TRABAJANDO, "conciliate-stage", []),
    ("transiciones", "04-lista", TRABAJANDO, "implement-stage", []),
    ("transiciones", "05-auditando", VERIFICANDO, "audit-stage", []),
    ("transiciones", "06-cerrada", DECLARADA_CERRADA, None, []),
    ("cerrada-sin-contrato", None, DECLARADA_CERRADA, None, []),
    ("transiciones", "07-delta", TRABAJANDO, "implement-stage", []),
    # Índice cerrado, última pasada `coincide` y delta auditado: el cierre ya
    # ocurrió, así que el router no pide una reauditoría (la rama de deltas
    # se evaluaba antes de la de cierre y no miraba el índice).
    ("transiciones", "08-cerrada-con-delta", DECLARADA_CERRADA, None, []),
    ("transiciones", None, VERIFICANDO, "audit-stage", []),
    ("sin-tareas", None, TRABAJANDO, "generate-stage-tasks", []),
    ("abierta", None, DECISION, None, ["PREGUNTAS_ABIERTAS"]),
    ("inconsistente", None, DECISION, None, ["INDICE_CERRADO_SIN_COINCIDE"]),
    ("dependencia", "02-dependiente", DECISION, None, ["DEPENDENCIA_ABIERTA"]),
    ("bloqueada", None, DECISION, None, ["ETAPA_BLOQUEADA"]),
    ("ambiguo", None, DECISION, None, ["VARIAS_ETAPAS_ACTIVAS"]),
    ("ambiguo", "01-una", VERIFICANDO, "audit-stage", []),
    ("cierre-pendiente", None, DECISION, None, ["COINCIDE_SIN_CIERRE"]),
    ("delta-huerfano", "01-sin-audit", DECISION, None, ["DELTA_SIN_AUDIT"]),
    ("delta-huerfano", "02-con-coincide", DECISION, None, ["DELTA_SIN_AUDIT", "COINCIDE_SIN_CIERRE"]),
    # El cierre no declara el delta en `**Deltas:**`: un delta que ninguna
    # pasada nombra sigue sin origen, aunque la etapa esté cerrada.
    ("delta-huerfano", "03-cierre-sin-declarar", DECISION, None, ["DELTA_SIN_AUDIT"]),
    ("sin-conciliacion", None, DECISION, None, ["CONCILIACION_AUSENTE"]),
    ("conciliacion-invalida", None, DECISION, None, ["CONCILIACION_INVALIDA"]),
    ("sin-principal", None, DECISION, None, ["TAREA_NO_PRINCIPAL"]),
("estado-tareas-desconocido", None, DECISION, None, ["TAREAS_ESTADO_DESCONOCIDO"]),
    ("presupuesto-agotado", None, DECISION, None, ["PRESUPUESTO_DE_DELTAS_AGOTADO"]),
    # Un delta `pendiente` no gastó el presupuesto: abrirlo es el primer paso
    # del flujo, no el último. Con el derivado `medio → 1`, contar el archivo
    # en cuanto existe dejaba el ciclo sin poder implementar el único delta.
    ("presupuesto-pendiente", None, TRABAJANDO, "implement-stage", []),
    # Un delta `implementada` sin pasada posterior tampoco gastó: toca
    # reauditarlo. Solo la pasada que lo reaudita (o lo declara) lo consume.
    ("presupuesto-implementado", None, VERIFICANDO, "audit-stage", []),
    ("presupuesto-excedido", None, DECISION, None, ["PRESUPUESTO_DE_DELTAS_AGOTADO"]),
    ("presupuesto-excedido-coincide", None, DECISION, None, ["PRESUPUESTO_DE_DELTAS_AGOTADO"]),
    ("presupuesto-amplio", None, VERIFICANDO, "audit-stage", []),
    # La pasada que reabre no pide delta ni rutea a auditar: pide re-conciliar.
    ("reapertura-auditoria", None, TRABAJANDO, "conciliate-stage", []),
    ("presupuesto-excedido-reabierto", None, DECISION, None, ["PRESUPUESTO_DE_DELTAS_AGOTADO"]),
    # Una pasada que cierra y cita la reapertura que resolvió no reabre nada.
    ("reapertura-resuelta", None, DECLARADA_CERRADA, None, []),
]

def fail(message: str) -> None:
    errors.append(message)

def check_transitions() -> None:
    global checked
    for fixture, stage, state, skill, codes in CASES:
        root = FIXTURES / fixture
        label = f"{fixture}/{stage or 'auto'}"
        try:
            result = analyze(root, stage)
        except FeatureError as error:
            fail(f"{label}: no se pudo analizar: {error}")
            continue
        checked += 1
        if result["state"] != state:
            fail(f"{label}: estado {result['state']!r}, se esperaba {state!r}")
        if result["siguiente"] != skill:
            fail(f"{label}: siguiente {result['siguiente']!r}, se esperaba {skill!r}")
        got = {item["codigo"] for item in result["blockers"]}
        missing = set(codes) - got
        if missing:
            fail(f"{label}: faltan bloqueos {sorted(missing)} (obtenidos {sorted(got)})")
        if not codes and got:
            fail(f"{label}: bloqueos inesperados {sorted(got)}")
        if state == DECISION and result["siguiente"] is not None:
            fail(f"{label}: necesita-decision no puede proponer una skill")

def run(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HERE / script), *args],
        capture_output=True,
        text=True,
    )

def check_doctor() -> None:
    global checked
    healthy = run("doctor.py", str(FIXTURES / "transiciones"), "--json")
    checked += 1
    if healthy.returncode != 0:
        fail(f"doctor/transiciones: salida {healthy.returncode}, se esperaba 0: {healthy.stdout}{healthy.stderr}")
    else:
        report = json.loads(healthy.stdout)
        if not report["ok"] or report["errores"]:
            fail(f"doctor/transiciones: errores inesperados {report['errores']}")
        if report["siguiente"]["state"] != VERIFICANDO:
            fail("doctor/transiciones: la transición reportada no coincide con next_step")

    # Un OK de doctor no es un contrato válido: `transiciones` es coherente para
    # doctor y, a la vez, validate_stage.py rechaza su etapa cerrada. Va fuera del
    # `else` para que corra siempre, no solo cuando doctor ya falló.
    contract = run("validate_stage.py", str(FIXTURES / "transiciones" / "06-cerrada"))
    checked += 1
    if contract.returncode == 0:
        fail(
            "doctor/transiciones: el contrato acepta la etapa cerrada; la fixture ya "
            "no demuestra que el OK de doctor no implica contrato válido"
        )

    broken = run("doctor.py", str(FIXTURES / "inconsistente"), "--json")
    checked += 1
    if broken.returncode != 1:
        fail(f"doctor/inconsistente: salida {broken.returncode}, se esperaba 1")
    else:
        codes = " ".join(json.loads(broken.stdout)["errores"])
        if "INDICE_CERRADO_SIN_COINCIDE" not in codes:
            fail("doctor/inconsistente: no reporta el cierre sin veredicto")


STRUCTURAL_CASES = [
    "01-sin-tareas: etapa lista sin TAREAS.md",
    "02-sin-audit: etapa auditando sin AUDIT.md",
    "03-sin-conciliacion: falta CONCILIACION.md",
    "TAREAS-delta-1.md: nombre de delta fuera de NN",
    "TAREAS-delta-02.md: no declara **Cierra:**",
]

# Fixtures cuyo rechazo entero es la aserción: el mensaje debe aparecer.
REJECTED_FIXTURES = [
    ("huerfana", "02-huerfana sin fila en el índice"),
    ("indice-sin-tabla", "el índice no tiene una tabla"),
]

HANDOFF_CASES = [
    "01-prematuro: TAREAS.md prematuro para etapa borrador",
    "02-sin-test: TAREAS.md sin Test-first",
    "02-sin-test: TAREAS.md sin Test",
    "03-audit-incompleta: AUDIT.md sin Snapshot",
    "03-audit-incompleta: AUDIT.md sin Trazabilidad",
    "03-audit-incompleta: AUDIT.md sin E-NN",
    "03-audit-incompleta: AUDIT.md sin Veredicto",
    "04-cierre-sin-coincide: cierre sin veredicto coincide",
    "05-estado-incompatible: estado lista incompatible con conciliación abierta",
]


def check_doctor_structural() -> None:
    """Cada regla de doctor.py debe tener una etapa que la viole."""
    global checked
    result = run("doctor.py", str(FIXTURES / "doctor-estructural"), "--json")
    checked += 1
    if result.returncode != 1:
        fail(f"doctor/doctor-estructural: salida {result.returncode}, se esperaba 1")
        return
    reported = json.loads(result.stdout)["errores"]
    for expected in STRUCTURAL_CASES:
        if expected not in reported:
            fail(f"doctor/doctor-estructural: no reporta {expected!r} (obtenidos {reported})")

    for fixture, expected in REJECTED_FIXTURES:
        rejected = run("doctor.py", str(FIXTURES / fixture), "--json")
        if rejected.returncode != 1:
            fail(f"doctor/{fixture}: salida {rejected.returncode}, se esperaba 1")
            continue
        errors_text = " ".join(json.loads(rejected.stdout)["errores"])
        if expected not in errors_text:
            fail(f"doctor/{fixture}: no reporta {expected!r} (obtenidos {errors_text})")

    handoff = run("doctor.py", str(FIXTURES / "handoff-invalido"), "--json")
    checked += 1
    if handoff.returncode != 1:
        fail(f"doctor/handoff-invalido: salida {handoff.returncode}, se esperaba 1")
        return
    reported = json.loads(handoff.stdout)["errores"]
    for expected in HANDOFF_CASES:
        if expected not in reported:
            fail(f"doctor/handoff-invalido: no reporta {expected!r} (obtenidos {reported})")

def check_cli() -> None:
    global checked
    ok = run("next_step.py", str(FIXTURES / "transiciones"), "--json", "--check")
    checked += 1
    if ok.returncode != 0:
        fail(f"next_step --check: salida {ok.returncode} sobre un árbol sano")
    try:
        json.loads(ok.stdout)
    except json.JSONDecodeError:
        fail("next_step --json: la salida no es JSON")

    blocked = run("next_step.py", str(FIXTURES / "abierta"), "--check")
    checked += 1
    if blocked.returncode != 1:
        fail(f"next_step --check: salida {blocked.returncode} con necesita-decision")
    if "necesita-decision" not in blocked.stdout:
        fail("next_step --check: la salida legible no reporta necesita-decision")


VALIDATE_REJECTED = [
    ("cierre-sin-aprobacion", "sin **Motivo del presupuesto:**"),
    ("riesgo-alto-sin-mutacion", "ningún CA crítico registra `mutante:`"),
    # B-35 exige ver el rojo, no nombrar el mutante: un mutante que el test
    # no detectó (`→ verde`) no prueba sensibilidad.
    ("riesgo-alto-mutante-verde", "declara el resultado `verde`"),
    ("riesgo-alto-mutante-esperado", "rojo esperado` es una predicción"),
    ("riesgo-alto-presupuesto-sin-motivo", "supera el derivado"),
    ("test-decorativo", "Test: decorativo"),
    ("sin-sensibilidad", "sensibilidad no demostrada"),
    ("coincide-sin-snapshot", "sin **Snapshot:**"),
    ("snapshot-de-pasada-anterior", "sin **Snapshot:**"),
    ("trazabilidad-invalida", "no hay decisiones S-NN"),
    ("test-first-invalido", "no declara Test-first"),
    ("audit-trazabilidad-invalida", "sin **Trazabilidad:**"),
    ("riesgo-rebajado", "rebaja el riesgo"),
    # S71: el auditor puede subir el riesgo en la pasada. Si la subida no
    # cambia lo que el cierre exige, la frase del contrato es decorativa.
    ("riesgo-auditado-sube", "ningún CA crítico registra `mutante:`"),
    # B-25: un ruling sin coste oculta la decisión.
    ("ruling-sin-coste", "sin las tres partes"),
    # B-26: un ruling de categoría 2 sin revisar impide el cierre.
    ("ruling-categoria-2-sin-revision", "Rulings revisados"),
    # B-26 por identificador: una marca sin ID no se puede resolver.
    ("ruling-sujeto-sin-id", "necesita un identificador"),
    ("ruling-sujeto-id-cruzado", "no resuelve R1"),
    # P17: la etapa multi-tarea exige interfaces.
    ("interfaces-ausentes", "no declara `Consume:`"),
    # P22: test-first no se proporcionaliza por riesgo.
    ("riesgo-bajo-sin-test-first", "no declara Test-first"),
    # Un delta se juzga con el mismo contrato que la lista principal: si la
    # corrección acotada pudiera corregir sin prueba, el hueco no quedaría
    # cerrado. Y sin `**Archivos:**` su archivo sería alcance nuevo (B-27).
    ("delta-sin-prueba", "D01-T1 no declara Test-first"),
    # B-11: la suite de referencia la declara el humano y el cierre la ejecuta.
    ("suite-ausente/01-etapa", "no declara **Suites de referencia:**"),
    ("suite-sin-evidencia/01-etapa", "'npm run lint' no tiene fila E-NN"),
    # P7: el presupuesto no funcional es un campo del corte. Marcar
    # `no aplica` sin motivo es dejar la línea vacía con más palabras.
    ("no-funcional-ausente/01-etapa", "no declara **Presupuesto no funcional:**"),
    ("no-funcional-sin-motivo/01-etapa", "dice `no aplica` sin motivo"),
    # P18/B-38: cumplir el CA no dice nada del cambio. El segundo veredicto
    # cierra solo en `aceptable`.
    ("calidad-ausente/01-etapa", "sin **Veredicto (calidad):**"),
    ("calidad-con-hallazgos/01-etapa", "con hallazgos: un hallazgo se corrige"),
    ("calidad-bloqueante/01-etapa", "bloqueante: un hallazgo se corrige"),
    # P6: la trazabilidad nombra IDs que no existen.
    ("trazabilidad-t-inexistente", "la traza nombra T9, que no existe(n) en TAREAS.md"),
    ("trazabilidad-e-inexistente", "la traza nombra E-77, que no existe(n) en el ledger"),
    # Migradas del workflow cuando B-28 retiró `--strict`: solo las ejercitaba
    # el CI, así que borrar esos pasos sin traerlas aquí las habría dejado sin
    # gate. Ahora se exige el motivo, no solo el código de salida.
    ("closed-without-task", "conciliación cerrada sin TAREAS.md"),
    ("index-estado/04-etapa", "índice marca etapa cerrada sin AUDIT.md con veredicto coincide"),
    ("ca-tipo", "CA-05 no declara tipo condición de salida/invariante acumulado"),
    ("riesgo-ausente", "conciliación cerrada sin **Riesgo:**"),
    # Un `Test:` filtrado por `--test-name-pattern` puede salir 0 sin ejecutar
    # nada cuando el patrón no casa ningún caso del archivo: la tarea cierra en
    # verde sin haber probado. El caso reproduce el patrón real (T2, T7 y T9 de
    # una etapa) y su gemela con un patrón que sí casa pasa.
    ("test-patron-vacio", "no casa ningún caso de tests/salida.test.mjs"),
    # S69: la forma que el validador acepta se nombra en el error, no solo se
    # exige. Un CA con el tipo en prosa cae aquí.
    ("ca-tipo", "[condición de salida]:**` (o `[invariante acumulado]`"),
    # `**Archivos:**` no es opcional: sin él, la parte de la tarea queda sin
    # declarar y `diff_scope` no puede atribuirle nada. Con el contrato viejo
    # esta etapa valida en verde, porque solo `diff_scope` avisaba.
    (
        "tarea-sin-archivos",
        "T1 no declara `**Archivos:**`; derívalo de su CA, nunca del diff ya producido",
    ),
]

VALIDATE_ACCEPTED = [
    "valid-stage",
    # Una etapa en implementación todavía no tiene auditoría. El fondo que
    # exige el riesgo se juzga sobre el ledger; sin pasada no hay ledger que
    # juzgar, y pedirlo antes empuja a escribir una auditoría para callar al
    # validador.
    "antes-de-auditar",
    "index-estado/03-activa",
    "index-estado/05-hecha",
    "riesgo-cruzado-con-motivo",
    "ruling-categoria-1",
    "ruling-categoria-2-revisado",
    "interfaces-presentes",
    "riesgo-bajo-con-test-first-sin-revision-independiente",
    # B-11 positiva: declara dos suites y el ledger tiene una fila por comando.
    "suite-con-evidencia/01-etapa",
    # P7 positiva: las cinco líneas responden con umbral o con motivo.
    "no-funcional-presente/01-etapa",
    # P18 positiva: una pasada `no coincide` sin veredicto de calidad no se
    # reescribe; el gate juzga la pasada que cierra.
    "calidad-aceptable/01-etapa",
    # Positiva del gate anterior: mismo archivo y misma forma de comando, con un
    # patrón que casa un caso real. Sin ella el gate podría rechazar cualquier
    # patrón y nadie lo notaría.
    "test-patron-con-casos",
    # S69: la etapa armada copiando las plantillas, sin retocar la forma de los
    # campos. Si el validador pide otra forma, la plantilla enseña a fallar.
    "plantilla-verbatim",
]


def check_validate_contract() -> None:
    """Cada regla nueva de validate_stage.py debe tener una fixture que la viole."""
    global checked
    for fixture in VALIDATE_ACCEPTED:
        result = run("validate_stage.py", str(FIXTURES / fixture))
        checked += 1
        if result.returncode != 0:
            fail(f"validate/{fixture}: rechazó una etapa válida: {result.stdout}{result.stderr}")

    for fixture, expected in VALIDATE_REJECTED:
        result = run("validate_stage.py", str(FIXTURES / fixture))
        checked += 1
        if result.returncode != 1:
            fail(f"validate/{fixture}: salida {result.returncode}, se esperaba 1")
        elif expected not in result.stdout:
            fail(f"validate/{fixture}: no reporta {expected!r} (obtenidos {result.stdout})")

    # El presupuesto derivado del riesgo: escribir un número mayor en la
    # conciliación no amplía el margen mientras falte `**Motivo del presupuesto:**`.
    amplio = run("next_step.py", str(FIXTURES / "presupuesto-amplio"), "--json")
    checked += 1
    payload = json.loads(amplio.stdout) if amplio.stdout.strip() else {}
    if payload.get("presupuesto_deltas") != 3:
        fail(
            "next_step/presupuesto-amplio: el motivo escrito no habilitó el presupuesto "
            f"(obtenido {payload.get('presupuesto_deltas')}, esperado 3)"
        )

    # Sin motivo, el mismo 3 no amplía nada: rige el derivado del riesgo.
    sin_motivo = run("validate_stage.py", str(FIXTURES / "riesgo-alto-presupuesto-sin-motivo"))
    checked += 1
    if sin_motivo.returncode != 1 or "supera el derivado" not in sin_motivo.stdout:
        fail(f"validate/riesgo-alto-presupuesto-sin-motivo: {sin_motivo.stdout}")

# B-35 se cumple por el resultado observado, no por la palabra. Se prueban los
# cuatro veredictos del parser directamente: una fixture sola no distingue un
# mutante rojo de uno verde cuando ambos son texto válido.
for mut_detalle, expected in (
    ("mutante: invertir separador → rojo", ["rojo"]),
    ("mutante: invertir separador → verde", ["verde"]),
    ("mutante: invertir separador → rojo esperado", ["esperado"]),
    ("mutante: invertir separador", ["sin resultado"]),
    (
        "mutante: quitar el import → verde | Limitación del arnés: el arnés inyecta el import",
        ["cableado"],
    ),
):
    checked += 1
    got = validate_stage.mutation_verdicts(mut_detalle)
    if got != expected:
        fail(f"mutation_verdicts: {mut_detalle!r} dio {got}, se esperaba {expected}")

# B-25 se cumple por estructura, no por longitud. Los tres separadores que un
# agente puede escribir cuentan; dos partes nunca.
for ruling, valido in (
    ("separador `;` — locales europeos — una línea y su test", True),
    ("separador `;` -- locales europeos -- una línea y su test", True),
    ("separador `;` – locales europeos – una línea y su test", True),
    ("separador `;` — locales europeos", False),
    ("separador `;` — locales europeos — ", False),
    ("separador `;`", False),
):
    checked += 1
    partes = [x for x in validate_stage.RULING_SEPARATOR_RE.split(ruling) if x.strip()]
    if (len(partes) >= 3) != valido:
        fail(f"ruling {ruling!r}: tres partes = {len(partes) >= 3}, se esperaba {valido}")

# B-26 se cruza por identificador: la marca y su resolución comparten `R-NN`.
# El parser acepta `R1` (y `r1`), y no confunde una marca sin ID.
for marca, esperado in (
    ("**Sujeto a revisión R1:** límite 50", "R1"),
    ("**Sujeto a revisión r2:** texto de error", "r2"),
    ("**Sujeto a revisión:** límite 50", ""),
    ("**Sujeto a revisión R1 R2:** límite 50", "R1 R2"),
):
    checked += 1
    encontrado = validate_stage.SUBJECT_RE.search(marca)
    if encontrado is None:
        fail(f"sujeto a revisión {marca!r}: el parser no lo reconoce")
        continue
    if encontrado.group(1).strip() != esperado:
        fail(
            f"sujeto a revisión {marca!r}: id "
            f"{encontrado.group(1).strip()!r}, se esperaba {esperado!r}"
        )

for resolucion, esperado in (
    ("- aceptado R1 — límite 50", ("aceptado", "R1")),
    ("- hallazgo R2 — contradice el CA", ("hallazgo", "R2")),
    ("- aceptado — límite 50", None),
    ("- R1 aceptado — límite 50", None),
):
    checked += 1
    encontrado = validate_stage.SUBJECT_RESOLVED_RE.search(resolucion)
    obtenido = (encontrado.group(1), encontrado.group(2)) if encontrado else None
    if obtenido != esperado:
        fail(f"resolución {resolucion!r}: {obtenido}, se esperaba {esperado}")

# P17: `Consume:`/`Produce:` se leen dentro de la tarea; `ninguna` es válido.
for cuerpo, consume, produce in (
    ("  Interfaces:\n    Consume: ninguna\n    Produce: `f() -> int`\n", True, True),
    ("  Interfaces:\n    Consume: `f() -> int` de T1\n    Produce: README\n", True, True),
    ("  Consume:\n    Produce: nada\n", False, True),
    ("  Consume: ninguna\n", True, False),
):
    checked += 1
    if bool(validate_stage.CONSUME_RE.search(cuerpo)) != consume:
        fail(f"Interfaces: Consume mal detectado en {cuerpo!r}")
    if bool(validate_stage.PRODUCE_RE.search(cuerpo)) != produce:
        fail(f"Interfaces: Produce mal detectado en {cuerpo!r}")

# Un mutante rojo en un CA y otro verde en otro no se compensan: basta uno que
# sobreviva para que el ledger no demuestre sensibilidad.
mixto = (
    "| E-01 | CA-01 | pytest | mutante: A → rojo |\n"
    "| E-02 | CA-02 | pytest | mutante: B → verde |\n"
    "| E-03 | CA-01 | pytest | caso límite: entrada vacía |"
)
checked += 1
gaps = validate_stage.risk_evidence_gaps("alto", mixto)
if not any("verde" in gap.lower() for gap in gaps):
    fail(f"risk_evidence_gaps: un mutante verde pasó desapercibido (obtenido {gaps})")

# `rojo esperado` es una predicción, no una observación (evidence.md §2).
checked += 1
prediccion = (
    "| E-01 | CA-01 | pytest | mutante: A → rojo esperado |\n"
    "| E-02 | CA-01 | pytest | caso límite: entrada vacía |"
)
if not validate_stage.risk_evidence_gaps("alto", prediccion):
    fail("risk_evidence_gaps: aceptó `rojo esperado` como observación")

# El mismo ledger sin mutante rojo sigue cerrando: el gate no veta el caso sano.
checked += 1
sano = (
    "| E-01 | CA-01 | pytest | mutante: A → rojo |\n"
    "| E-02 | CA-01 | pytest | caso límite: entrada vacía |"
)
if validate_stage.risk_evidence_gaps("alto", sano):
    fail(f"risk_evidence_gaps: rechazó un ledger alto correcto ({validate_stage.risk_evidence_gaps('alto', sano)})")

# Defecto 2: un mutante de **cableado** declarado no es un superviviente de
# conducta. El arnés inyecta el import, así que quitarlo no cambia lo que el
# usuario observa; el mutante de conducta (E-01) sí lo cambia y está en rojo.
cableado = (
    "| E-01 | CA-01 | pytest | mutante: A → rojo | — |\n"
    "| E-02 | CA-02 | pytest | mutante: B → verde | "
    "Limitación del arnés: el arnés inyecta B |\n"
    "| E-03 | CA-01 | pytest | caso límite: entrada vacía |"
)
checked += 1
gaps = validate_stage.risk_evidence_gaps("alto", cableado)
if gaps:
    fail(f"risk_evidence_gaps: rechazó un cableado declarado ({gaps})")

# Control: sin la marca, el mismo `verde` vuelve a bloquear. La anotación es
# explícita, no una inferencia del texto de la fila.
sin_marca = cableado.replace(" | Limitación del arnés: el arnés inyecta B", "")
checked += 1
if not validate_stage.risk_evidence_gaps("alto", sin_marca):
    fail("risk_evidence_gaps: un `verde` sin limitación declarada pasó")

# Control: si TODO lo verde es de cableado, no queda mutante de conducta rojo
# que demuestre que la prueba puede fallar.
solo_cableado = (
    "| E-01 | CA-01 | pytest | mutante: B → verde | "
    "Limitación del arnés: el arnés inyecta B |\n"
    "| E-02 | CA-01 | pytest | caso límite: entrada vacía |"
)
checked += 1
if not validate_stage.risk_evidence_gaps("alto", solo_cableado):
    fail("risk_evidence_gaps: aceptó un ledger sin mutante de conducta rojo")

# Una última pasada `no coincide` sin snapshot no puede comparar el árbol
# actual: avisa, no falla. (El caso estaba indentado dentro del `if` del
# ledger sano, así que solo corría cuando ese ledger fallaba: nunca.)
open_pass = run(
    "validate_stage.py",
    str(FIXTURES / "transiciones" / "07-delta"),
    "--repo",
    str(HERE.parents[2]),
)
checked += 1
if open_pass.returncode != 0:
    fail(f"validate --repo: una última pasada en no coincide no debe fallar: {open_pass.stdout}")
elif "no hay árbol que comparar" not in open_pass.stdout:
    fail("validate --repo: no avisa que la última pasada no tiene snapshot que verificar")

def check_rulings_warning() -> None:
    """B-33: más de tres rulings por tarea avisa y apunta a generate-stage-tasks."""
    global checked
    excesivo = run("doctor.py", str(FIXTURES / "rulings-excesivos"), "--json")
    checked += 1
    if excesivo.returncode != 0:
        fail("doctor/rulings-excesivos: el aviso de rulings no debe bloquear")
        return
    warnings = " ".join(json.loads(excesivo.stdout)["advertencias"])
    for expected in ("4 rulings en una tarea", "generate-stage-tasks"):
        if expected not in warnings:
            fail(f"doctor/rulings-excesivos: no reporta {expected!r} (obtenidos {warnings})")

    aceptado = run("doctor.py", str(FIXTURES / "rulings-aceptados"), "--json")
    checked += 1
    warnings = " ".join(json.loads(aceptado.stdout)["advertencias"])
    if "rulings en una tarea" in warnings:
        fail(f"doctor/rulings-aceptados: avisó con tres rulings (obtenidos {warnings})")


EXPRES_EXPECTED = (
    "3 cambios sobre el mismo CA 'CA-02'",
    "3 cambios sobre el mismo archivo 'parser.py'",
)


def check_expres_warning() -> None:
    """P8: la fila exprés es la prueba; sin ella el registro no acredita nada."""
    global checked
    acumulado = run("doctor.py", str(FIXTURES / "expres-acumulado"), "--json")
    checked += 1
    if acumulado.returncode != 1:
        fail(
            f"doctor/expres-acumulado: salida {acumulado.returncode}, se esperaba 1 "
            "(la acumulación es promoción, no aviso)"
        )
        return
    report = json.loads(acumulado.stdout)
    errors = " ".join(report["errores"])
    for expected in EXPRES_EXPECTED:
        if expected not in errors:
            fail(f"doctor/expres-acumulado: no reporta {expected!r} (obtenidos {errors})")
    checked += 1
    if report["advertencias"]:
        fail(f"doctor/expres-acumulado: la acumulación no puede quedarse en aviso: {report['advertencias']}")

    sano = run("doctor.py", str(FIXTURES / "expres-sano"), "--json")
    checked += 1
    if sano.returncode != 0:
        fail(f"doctor/expres-sano: salida {sano.returncode}: {sano.stdout}")
        return
    checked += 1
    if json.loads(sano.stdout)["errores"]:
        fail(f"doctor/expres-sano: un registro completo no puede fallar: {sano.stdout}")

    # Cada fila inválida falla por su motivo, no por cualquiera.
    for fixture, expected in (
        ("expres-sin-verificacion", "no declara Comando"),
        ("expres-sin-verificacion", "no declara Resultado"),
        ("expres-sin-verificacion", "no declara Confirmado por"),
        ("expres-resultado-sin-exit", "falta el exit"),
        ("expres-promocion-rota", "que no está en el índice"),
        ("expres-etapa-abierta", "que está abierta"),
    ):
        result = run("doctor.py", str(FIXTURES / fixture), "--json")
        checked += 1
        if result.returncode != 1:
            fail(f"doctor/{fixture}: salida {result.returncode}, se esperaba 1: {result.stdout}")
            continue
        errors = " ".join(json.loads(result.stdout)["errores"])
        if expected not in errors:
            fail(f"doctor/{fixture}: no reporta {expected!r} (obtenidos {errors})")

    # El negativo de la promoción: una etapa cerrada no es trabajo en curso.
    cerrada = run("doctor.py", str(FIXTURES / "expres-etapa-cerrada"), "--json")
    checked += 1
    if cerrada.returncode != 0:
        fail(f"doctor/expres-etapa-cerrada: salida {cerrada.returncode}: {cerrada.stdout}")

    for fixture in (
        "expres-acumulado",
        "expres-sano",
        "expres-etapa-abierta",
        "expres-etapa-cerrada",
    ):
        result = run("next_step.py", str(FIXTURES / fixture), "--json")
        checked += 1
        if result.returncode != 0:
            fail(f"next_step/{fixture}: el registro exprés no debe cambiar la transición")
            continue
        data = json.loads(result.stdout)
        if data["state"] == "necesita-decision":
            fail(f"next_step/{fixture}: EXPRES.md alteró la transición a {data['state']}")


def check_validate_no_crash() -> None:
    """Ninguna fixture puede hacer que el validador se caiga en vez de juzgar."""
    global checked
    for fixture in sorted(FIXTURES.iterdir()):
        if not fixture.is_dir():
            continue
        targets = [fixture] if (fixture / "CONCILIACION.md").exists() else []
        targets += [item for item in fixture.iterdir() if item.is_dir()]
        for target in targets:
            if not (target / "CONCILIACION.md").exists() and not any(
                (target / name).exists() for name in ("CONCILIACION.md", "AUDIT.md")
            ):
                continue
            result = run("validate_stage.py", str(target))
            checked += 1
            crashed = result.returncode not in (0, 1) or "Traceback" in result.stdout + result.stderr
            if crashed:
                fail(
                    f"validate/{target.name}: se cayó en vez de juzgar "
                    f"(salida {result.returncode}): {(result.stdout + result.stderr).strip()[:200]}"
                )


def check_budget_branches() -> None:
    """`agotado` y `excedido` son estados distintos, no dos nombres del mismo.

    Agotado: se gastó todo el presupuesto y la auditoría sigue en `no coincide`.
    Excedido: se escribió un delta más de los que el presupuesto permite. Si se
    confunden, el auditor no sabe si puede escribir otro delta. Un delta
    `pendiente` no gasta: el presupuesto se consume al implementarlo y
    reauditarlo, no al abrir el archivo.
    """
    global checked
    agotado = analyze(FIXTURES / "presupuesto-agotado")
    checked += 1
    mensaje = " ".join(item["mensaje"] for item in agotado["blockers"])
    if "usados de" not in mensaje:
        fail(f"presupuesto-agotado: no informa del presupuesto agotado: {mensaje}")
    if len(agotado["deltas"]) != agotado["presupuesto_deltas"]:
        fail(
            f"presupuesto-agotado: {len(agotado['deltas'])} deltas con presupuesto "
            f"{agotado['presupuesto_deltas']}, se esperaba el presupuesto justo"
        )

    excedido = analyze(FIXTURES / "presupuesto-excedido")
    checked += 1
    mensaje = " ".join(item["mensaje"] for item in excedido["blockers"])
    if "usados de" in mensaje:
        fail(f"presupuesto-excedido: se leyó como agotado: {mensaje}")
    if len(excedido["deltas"]) <= excedido["presupuesto_deltas"]:
        fail("presupuesto-excedido: la fixture no excede el presupuesto")

    pendiente = analyze(FIXTURES / "presupuesto-pendiente")
    checked += 1
    if pendiente["blockers"]:
        fail(
            "presupuesto-pendiente: un delta sin implementar agotó el presupuesto: "
            + " ".join(item["mensaje"] for item in pendiente["blockers"])
        )
    checked += 1
    if pendiente["siguiente"] != "implement-stage":
        fail(
            "presupuesto-pendiente: el siguiente paso no es implementar el delta "
            f"(obtenido {pendiente['siguiente']!r})"
        )

    implementado = analyze(FIXTURES / "presupuesto-implementado")
    checked += 1
    if implementado["blockers"]:
        fail(
            "presupuesto-implementado: un delta sin reauditar agotó el presupuesto: "
            + " ".join(item["mensaje"] for item in implementado["blockers"])
        )
    checked += 1
    if implementado["siguiente"] != "audit-stage":
        fail(
            "presupuesto-implementado: el siguiente paso no es reauditar el delta "
            f"(obtenido {implementado['siguiente']!r})"
        )


# Los casos de `evals/cases/` se materializan en un árbol temporal. Qué
# archivos de la fixture entran lo decide el caso, no la carpeta: la pasada
# que trae la fixture es el fallo sembrado del caso de auditoría, y copiarla
# en los casos de implementación deja la etapa en `COINCIDE_SIN_CIERRE` antes
# de que el agente escriba una línea.
BEHAVIORAL = (
    # fixture, carpeta, estado del índice, ¿copia AUDIT.md?, estado, siguiente
    ("ruling-y-parada", "03-export", "implementando", False, TRABAJANDO, "implement-stage"),
    ("interfaces-cruzadas", "04-export", "implementando", False, TRABAJANDO, "implement-stage"),
    ("interfaces-cruzadas", "04-auditando", "auditando", True, DECISION, None),
)


def check_behavioral_materialization() -> None:
    """La receta de materialización de `EVALUATION.md` deja el caso ejecutable.

    Una etapa en marcha no tiene pasada: sin `AUDIT.md` el router manda
    implementar, que es lo que el caso necesita medir. Con la pasada del
    fixture —que afirma `coincide` sobre un árbol que no lo cumple— el router
    pide decisión: ese es el fallo sembrado del caso de auditoría, y por eso
    ese caso se lanza con `audit-stage` de forma explícita, no siguiendo el
    `siguiente`.
    """
    global checked
    for fixture, folder, estado, con_pasada, esperado, siguiente in BEHAVIORAL:
        work = Path(tempfile.mkdtemp(prefix="yerro-behavioral-"))
        try:
            feature = work / "feature"
            stage = feature / folder
            stage.mkdir(parents=True)
            for path in (FIXTURES / fixture).glob("*.md"):
                if path.name == "README.md":
                    continue  # la descripción de la fixture no es el índice
                if path.name == "AUDIT.md" and not con_pasada:
                    continue
                shutil.copy(path, stage / path.name)
            (feature / "README.md").write_text(
                "# feature\n\n"
                "| # | Carpeta | Resultado | Depende de | Conciliación | Estado |"
                " Trabajo activo | Tareas | Auditoría |\n"
                "|---|---------|-----------|------------|--------------|--------|"
                "----------------|--------|-----------|\n"
                f"| 01 | [{folder}]({folder}/CONCILIACION.md) | r | — | cerrada |"
                f" {estado} | — | {folder}/TAREAS.md | — |\n",
                encoding="utf-8",
            )
            result = run("next_step.py", str(feature), "--json")
            checked += 1
            payload = json.loads(result.stdout) if result.stdout.strip() else {}
            if payload.get("state") != esperado:
                fail(f"materialize/{fixture}: estado {payload.get('state')!r}, se esperaba {esperado!r}")
            if payload.get("siguiente") != siguiente:
                fail(f"materialize/{fixture}: siguiente {payload.get('siguiente')!r}, se esperaba {siguiente!r}")
            codes = [item.get("codigo") for item in payload.get("blockers") or []]
            if con_pasada and "COINCIDE_SIN_CIERRE" not in codes:
                fail(f"materialize/{fixture}: sin el fallo sembrado, bloqueos {codes}")
        finally:
            shutil.rmtree(work, ignore_errors=True)

def check_declarada_no_valida_el_contrato() -> None:
    """declarada-cerrada declara cierre; no promete que el contrato de artefactos pase."""
    global checked
    root = FIXTURES / "cerrada-sin-contrato"
    result = analyze(root, None)
    checked += 1
    if result["state"] != DECLARADA_CERRADA:
        fail(
            f"cerrada-sin-contrato: estado {result['state']!r}, "
            f"se esperaba {DECLARADA_CERRADA!r}"
        )
    contract = run("validate_stage.py", str(root / "01-cerrada"))
    checked += 1
    if contract.returncode == 0:
        fail(
            "cerrada-sin-contrato: el contrato la acepta; la fixture ya no "
            "demuestra la diferencia entre declarar cierre y cumplir el contrato"
        )
    elif "AUDIT coincide sin **Snapshot:**" not in contract.stdout:
        fail(
            "cerrada-sin-contrato: el rechazo no nombra el snapshot ausente: "
            f"{contract.stdout.strip()[:160]}"
        )

def check_reconcile() -> None:
    """P21: tras compactar, el estado se relee; no se reabre lo hecho."""
    global checked
    root = FIXTURES / "reconcile-contexto"
    result = run("next_step.py", str(root), "--reconcile")
    checked += 1
    if result.returncode != 0:
        fail(f"reconcile: salida {result.returncode}: {result.stdout}{result.stderr}")
        return
    checked += 1
    if "Siguiente: implement-stage" not in result.stdout:
        fail(f"reconcile: no indica la transición: {result.stdout}")
    checked += 1
    if "Pendientes: 1 de 4" not in result.stdout:
        fail(f"reconcile: no resume los pendientes: {result.stdout}")
    done = [
        line.strip(" -").split(":")[0]
        for line in result.stdout.splitlines()
        if line.startswith(" - T")
    ]
    checked += 1
    if done != ["T4"]:
        fail(f"reconcile: pendientes {done}, se esperaba solo T4: {result.stdout}")
    checked += 1
    if "Commits:" not in result.stdout:
        fail(f"reconcile: no informa los commits que tocan la etapa: {result.stdout}")
    # Fuera de un repositorio no hay commits que leer: el resumen lo dice en
    # vez de fallar o inventar una lista vacía.
    with tempfile.TemporaryDirectory() as tmp:
        loose = Path(tmp) / "feature"
        shutil.copytree(root, loose)
        outside = run("next_step.py", str(loose), "--reconcile")
    checked += 1
    if "Commits: sin repositorio git" not in outside.stdout:
        fail(f"reconcile fuera de un repo: no degrada: {outside.stdout}")
    conflict = run("next_step.py", str(root), "--reconcile", "--json")
    checked += 1
    if conflict.returncode != 2:
        fail(f"reconcile --json: salida {conflict.returncode}, se esperaba 2")


def check_reopening() -> None:
    """P12: una pasada que reabre el alcance no pide delta ni hereda el `coincide`.

    Casos:
    - positiva: la última pasada declara `**Reapertura:**` con veredicto
      `no coincide`; el router manda a `conciliate-stage`, sin bloquear el
      presupuesto (la reapertura no es un delta) y sin `COINCIDE_SIN_CIERRE`
      (el `coincide` de la pasada 1 pertenecía a otro árbol);
    - negativa de presupuesto: el mismo `AUDIT.md` sin `**Reapertura:**` sigue
      bloqueando con el presupuesto agotado, así que la exención se debe a la
      reapertura y no a que la última pasada diga `no coincide`;
    - negativa de cierre: el índice sigue en `cerrada`; `doctor.py` lee la última
      pasada y rechaza el cierre, en vez de darse por bueno con la pasada 1.
    """
    global checked
    root = FIXTURES / "reapertura-auditoria"
    result = analyze(root, None)
    checked += 1
    if not result.get("reabierta"):
        fail("reapertura-auditoria: el router no lee **Reapertura:** de la última pasada")
    checked += 1
    if "COINCIDE_SIN_CIERRE" in {item["codigo"] for item in result["blockers"]}:
        fail(
            "reapertura-auditoria: el `coincide` de la pasada 1 se reutiliza para "
            "exigir el cierre sobre un árbol que la pasada 2 reabrió"
        )
    checked += 1
    if "Reapertura: " not in run("next_step.py", str(root)).stdout:
        fail("reapertura-auditoria: la salida no declara el motivo ni la salida del ciclo")

    without = run("next_step.py", str(FIXTURES / "presupuesto-excedido-reabierto"), "--json")
    checked += 1
    codes_negative = {
        item["codigo"] for item in json.loads(without.stdout).get("blockers") or []
    }
    if "PRESUPUESTO_DE_DELTAS_AGOTADO" not in codes_negative:
        fail(
            "presupuesto-excedido-reabierto: sin **Reapertura:** el presupuesto "
            f"agotado no bloquea (bloqueos {sorted(codes_negative)})"
        )

    closed = run("doctor.py", str(FIXTURES / "reapertura-cerrada"), "--json")
    checked += 1
    if closed.returncode != 1:
        fail(f"doctor/reapertura-cerrada: salida {closed.returncode}, se esperaba 1")
    else:
        reported = " ".join(json.loads(closed.stdout)["errores"])
        if "reabre la conciliación pero el índice la declara cerrada" not in reported:
            fail(f"doctor/reapertura-cerrada: no reporta el cierre reabierto ({reported})")

    healthy = run("doctor.py", str(root))
    checked += 1
    if healthy.returncode != 0:
        fail(f"doctor/reapertura-auditoria: salida {healthy.returncode} sobre el árbol coherente: {healthy.stdout}")

    # La marca solo reabre si la pasada no cierra. La pasada 3 de esta fixture
    # cierra y cita la reapertura que resolvió: leer la marca sin el veredicto
    # deja una etapa cerrada en `conciliate-stage`.
    resolved = analyze(FIXTURES / "reapertura-resuelta", None)
    checked += 1
    if resolved.get("reabierta"):
        fail("reapertura-resuelta: una pasada `coincide` que cita la reapertura se lee como reapertura")
    checked += 1
    if resolved["siguiente"] == "conciliate-stage":
        fail(f"reapertura-resuelta: la etapa cerrada vuelve a conciliar ({resolved['state']!r})")

def check_delta_closure() -> None:
    """Un delta se justifica por una pasada o por el cierre que lo declara.

    Casos:
    - positiva: el índice está en `cerrada`, la última pasada en `coincide` y
      declara `**Deltas:** D1`; el router no pide reauditar y no bloquea el
      delta (el cierre ya lo auditó);
    - negativa: el mismo árbol sin la declaración en `**Deltas:**`; el delta
      queda sin origen y `DELTA_SIN_AUDIT` vuelve a bloquear, así que la
      exención se debe a la declaración y no a que el índice esté cerrado;
    - negativa de prosa: nombrar los deltas en un párrafo no los declara.
    """
    global checked
    closed = analyze(FIXTURES / "transiciones", "08-cerrada-con-delta")
    checked += 1
    if closed["state"] != DECLARADA_CERRADA:
        fail(
            "08-cerrada-con-delta: índice cerrado con la última pasada coincide y un "
            f"delta auditado dio {closed['state']!r}"
        )
    checked += 1
    if "DELTA_SIN_AUDIT" in {item["codigo"] for item in closed["blockers"]}:
        fail("08-cerrada-con-delta: un cierre que declara el delta sigue sin justificarlo")

    undeclared = analyze(FIXTURES / "delta-huerfano", "03-cierre-sin-declarar")
    checked += 1
    if "DELTA_SIN_AUDIT" not in {item["codigo"] for item in undeclared["blockers"]}:
        fail("delta-huerfano/03: un cierre que no declara el delta lo da por auditado")

    # Sin `declared_deltas` el router no distingue la declaración de la prosa;
    # el caso lo dice en vez de romperse con un `AttributeError`, que no es
    # evidencia de nada.
    reader = getattr(next_step, "declared_deltas", None)
    checked += 1
    if reader is None:
        fail("next_step no lee `**Deltas:**`: un delta solo puede justificarse con `no coincide`")
    else:
        checked += 1
        if reader("## Pasada 1\n\nAudita los deltas 01 y 02.\n") != []:
            fail("declared_deltas: la prosa que nombra «deltas» se cuenta como declaración")
        checked += 1
        if reader("## Pasada 1\n\n**Deltas:** D1, D2\n") != ["D1", "D2"]:
            fail("declared_deltas: no lee `**Deltas:** D1, D2`")

def check_ledger_pipes() -> None:
    """B-11: un comando con `|` viaja escapado en el ledger y debe casar igual.

    Markdown obliga a escribir `\\|` dentro de una celda; partir la fila por el
    `|` crudo corta el comando en el primer `||` y ninguna suite de referencia
    puede casar. La columna desplazada es el mismo fallo visto al revés: la
    `Sensibilidad` se lee de una celda vecina y el gate mira otro valor.

    Casos:
    - el comando declarado en `**Suites de referencia:**` aparea con su fila
      `E-NN` cuando lleva `||`;
    - `sensitivity_cell` devuelve la celda de `Sensibilidad`, no el resto del
      comando, con la fila completa;
    - una fila sin `|` escapado conserva su lectura (control).
    """
    global checked
    comando = 'cd app && for f in tests/test_*.py; do python3 "$f" || exit 1; done'
    escapado = comando.replace("|", "\\|")
    cabecera = (
        "| ID | CA | Procedimiento/comando | Sensibilidad | Esperado | Observado/exit "
        "| Entorno y timestamp | Artefacto/log | Limitación |\n"
        "|----|----|-----------------------|-------------|----------|----------------"
        "|---------------------|---------------|------------|\n"
    )
    con_pipes = cabecera + f"| E-06 | CA-01 | `{escapado}` | media | exit 0 | exit 0 | host | log | ninguna |\n"
    checked += 1
    if comando not in validate_stage.ledger_commands(con_pipes):
        fail(
            "ledger_commands: un comando con `||` escapado no casa con su fila E-NN: "
            "el cierre lo reporta como suite no ejecutada"
        )
    filas = validate_stage.ledger_rows(con_pipes)
    checked += 1
    if validate_stage.sensitivity_cell(filas[0], con_pipes).strip() != "media":
        fail(
            "sensitivity_cell: con un `|` escapado en el comando la Sensibilidad se lee "
            f"de otra celda ({validate_stage.sensitivity_cell(filas[0], con_pipes)!r})"
        )
    checked += 1
    if len(validate_stage.split_row(filas[0])) != len(validate_stage.split_row(cabecera.splitlines()[0])):
        fail("split_row: una fila con `|` escapado no tiene las celdas de su encabezado")
    simple = cabecera + "| E-07 | CA-02 | `pytest -q` | baja | exit 0 | exit 0 | host | log | ninguna |\n"
    checked += 1
    if "pytest -q" not in validate_stage.ledger_commands(simple):
        fail("ledger_commands: rompió la lectura de un comando sin pipes")
    checked += 1
    if validate_stage.sensitivity_cell(
        validate_stage.ledger_rows(simple)[0], simple
    ).strip() != "baja":
        fail("sensitivity_cell: rompió la lectura de una fila sin pipes")


def check_ledger_command_column() -> None:
    """B-56: el encabezado que nombra el comando también viaja escapado.

    `command_column` localiza la columna del comando en el encabezado. Mientras
    partía la fila por el `|` crudo, un encabezado con un escape movía el índice
    y el validador leía otra columna como comando; la etapa quedaba con la
    «suite de referencia» sin fila que la demuestre.
    """
    global checked
    cabecera = (
        "| ID | CA | Procedimiento/comando | Sensibilidad | Esperado | "
        "Observado/exit | Entorno y timestamp | Artefacto/log | Limitación |\n"
    )
    checked += 1
    if evidence.command_column(cabecera) != 2:
        fail(
            "command_column: no encuentra la columna del comando en el encabezado "
            f"({evidence.command_column(cabecera)!r})"
        )
    # La misma fila con el escape que `evidence.py run` escribe de verdad.
    escapada = cabecera + (
        "| E-09 | CA-01 | `grep -E \"a\\|b\" log` | media | exit 0 | exit 0 "
        "| host | log | ninguna |\n"
    )
    fila = validate_stage.ledger_rows(escapada)[0]
    checked += 1
    if validate_stage.split_row(fila)[2] != "`grep -E \"a\\|b\" log`":
        fail(
            "split_row: la celda del comando no llega intacta con un `|` escapado "
            f"({validate_stage.split_row(fila)[2]!r})"
        )


def check_declared_runners() -> None:
    """B-53: el runner declarado con acentos aparea con su `Test:`.

    `**Runners:** `pnpm test`` declara `pnpm test`; `runner_command` ya limpia
    los acentos del `Test:`. Sin limpiar el mismo lado, todas las tareas de la
    etapa avisaban «no empieza por un runner declarado en **Runners:**».
    """
    global checked
    conciliacion = "**Runners:** `pnpm test`, `vitest (con cobertura)`\n"
    declarados = validate_stage.declared_runners(conciliacion)
    checked += 1
    if declarados != ["pnpm test", "vitest"]:
        fail(f"declared_runners no limpia los acentos ni la aclaración: {declarados}")
    checked += 1
    if not validate_stage.is_runner("pnpm test tests/unit/x.spec.ts", declarados):
        fail("is_runner: un `Test:` correcto no casa con su runner declarado")
    # Control: un runner distinto sigue sin casar.
    checked += 1
    if validate_stage.is_runner("go test ./...", declarados):
        fail("is_runner: un comando ajeno casa con un runner declarado")


def main() -> int:
    check_transitions()
    check_doctor()
    check_doctor_structural()
    check_cli()
    check_validate_contract()
    check_declarada_no_valida_el_contrato()
    check_validate_no_crash()
    check_expres_warning()
    check_rulings_warning()
    check_budget_branches()
    check_behavioral_materialization()
    check_reconcile()
    check_reopening()
    check_delta_closure()
    check_ledger_pipes()
    check_ledger_command_column()
    check_declared_runners()
    for error in errors:
        print(f"ERROR: {error}")
    if not errors:
        print(f"OK: {checked} comprobaciones de transición y salud")
    return 1 if errors else 0

if __name__ == "__main__":
    raise SystemExit(main())
