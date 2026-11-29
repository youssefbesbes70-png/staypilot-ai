
from typing import Annotated
from itertools import combinations

from fastapi import APIRouter, Path, Query, Request

from ..arbio_schemas import (
    AdvanceEvent, BookingConflict, DatasetStatus, IncidentRelationship, Job, Knowledge, Party, ReplayState, Scenario,
    SimulatedAction, Snapshot, SourceConversation, SourceStay, SourceUnit, StartScenario,
)
from ..services.operations_errors import OperationError


router = APIRouter(prefix="/api/arbio", tags=["Arbio Scenario Lab · local staff"])
RunId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]


def source(request: Request) -> Snapshot:
    snapshot = request.app.state.scenario_lab.snapshot
    if snapshot is None:
        raise OperationError("Import the official dataset first", 409)
    return snapshot


@router.get("/status")
def status(request: Request) -> DatasetStatus:
    snapshot = request.app.state.scenario_lab.snapshot
    if snapshot is None:
        return DatasetStatus(imported=False)
    return DatasetStatus(imported=True, snapshot_at=snapshot.at, timezone=snapshot.timezone,
                         source_sha256=snapshot.digest, counts=snapshot.counts())


@router.get("/units")
def units(request: Request) -> list[SourceUnit]:
    return source(request).units


@router.get("/reservations")
def reservations(request: Request, unit_id: str | None = None) -> list[SourceStay]:
    return [stay for stay in source(request).reservations if unit_id is None or stay.unit_id == unit_id]


@router.get("/conversations")
def conversations(request: Request, reservation_id: str) -> list[SourceConversation]:
    return [row for row in source(request).conversations if row.reservation_id == reservation_id]


@router.get("/booking-conflicts")
def booking_conflicts(request: Request) -> list[BookingConflict]:
    by_unit = {}
    for stay in source(request).reservations:
        if stay.payment == "paid" and stay.lifecycle not in {"cancelled", "completed", "expired", "no_show"}:
            by_unit.setdefault(stay.unit_id, []).append(stay)
    conflicts = []
    for unit_id, stays in by_unit.items():
        for a, b in combinations(stays, 2):
            start, end = max(a.arrival, b.arrival), min(a.departure, b.departure)
            if start < end:
                conflicts.append(BookingConflict(unit_id=unit_id, reservation_ids=sorted((a.id, b.id)),
                                                 overlap_starts=start, overlap_ends=end))
    return conflicts


@router.get("/people")
def people(request: Request) -> list[Party]:
    return source(request).people


@router.get("/jobs")
def jobs(request: Request, unit_id: str | None = None) -> list[Job]:
    return [job for job in source(request).jobs if unit_id is None or job.unit_id == unit_id]


@router.get("/knowledge")
def knowledge(request: Request, unit_id: str | None = Query(default=None)) -> list[Knowledge]:
    snapshot = source(request)
    if unit_id is None:
        return snapshot.knowledge
    unit = next((row for row in snapshot.units if row.id == unit_id), None)
    if unit is None:
        raise OperationError("Unit not found", 404)
    scopes = {unit.id, unit.building_id, unit.property_id, unit.city_id}
    return [entry for entry in snapshot.knowledge if scopes.intersection(entry.resource_ids)]


@router.get("/scenarios")
def scenarios(request: Request) -> list[Scenario]:
    return source(request).scenarios


@router.post("/scenarios/runs", status_code=201)
def begin(payload: StartScenario, request: Request) -> ReplayState:
    return request.app.state.scenario_lab.start(payload.scenarios)


@router.get("/scenarios/runs/{run_id}")
def state(run_id: RunId, request: Request) -> ReplayState:
    return request.app.state.scenario_lab.operation(run_id, "state")


@router.post("/scenarios/runs/{run_id}/next")
def advance(run_id: RunId, request: Request, payload: AdvanceEvent | None = None) -> ReplayState:
    return request.app.state.scenario_lab.operation(run_id, "next", payload.event_id if payload else None)


@router.post("/scenarios/runs/{run_id}/actions")
def action(run_id: RunId, payload: SimulatedAction, request: Request) -> ReplayState:
    return request.app.state.scenario_lab.operation(run_id, "action", payload.action)


@router.post("/scenarios/runs/{run_id}/reset")
def reset(run_id: RunId, request: Request) -> ReplayState:
    return request.app.state.scenario_lab.operation(run_id, "reset")


@router.get("/scenarios/runs/{run_id}/incidents")
def relationships(run_id: RunId, request: Request) -> list[IncidentRelationship]:
    return request.app.state.scenario_lab.operation(run_id, "state").incidents
