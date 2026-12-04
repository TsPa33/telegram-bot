"""The owner takes a vehicle out of the active garage although it has sales, reserves or stock.

Nothing is erased: reserves are released, the remaining stock is written off and the cards move to the archive.
Finished sales, orders and the ledger stay as they are. Erasing test data is the separate staging-only
vehicle_delete.purge() and app.purge_test_workspace.
"""
from sqlalchemy import func, or_, select

from fastapi import HTTPException

from app.models import Operation, Order, OrderLine, Part, Vehicle, now
from app.schemas import StockInput
from app.services import orders
from app.services.inventory import owned, record, snapshot, stock

KEY = "removed"
REASON = "Автомобіль видалено з гаража власником"


def _parts(db, vehicle, lock=False):
    query = select(Part).where(Part.account_id == vehicle.account_id, Part.vehicle_id == vehicle.id).order_by(Part.id)
    return list(db.scalars(query.with_for_update().execution_options(populate_existing=True) if lock else query))


def _open_orders(db, vehicle, lock=False):
    """Orders that are not sold yet and contain a part of this vehicle."""
    ids = select(OrderLine.order_id).join(Part, Part.id == OrderLine.part_id).where(
        OrderLine.account_id == vehicle.account_id, OrderLine.active, Part.vehicle_id == vehicle.id)
    query = select(Order).where(Order.account_id == vehicle.account_id, Order.id.in_(ids), Order.sold_at.is_(None),
                                Order.status.in_(("new", "reserved", "shipped"))).order_by(Order.id)
    return list(db.scalars(query.with_for_update().execution_options(populate_existing=True) if lock else query))


def preview(db, vehicle):
    parts, waiting = _parts(db, vehicle), _open_orders(db, vehicle)
    stocked = [part for part in parts if part.quantity]
    sales = db.scalar(select(func.count()).select_from(Operation).where(
        Operation.account_id == vehicle.account_id, Operation.type == "sale",
        or_(Operation.vehicle_id == vehicle.id, Operation.part_id.in_([part.id for part in parts]))))
    return dict(vehicle_id=vehicle.id, removed=KEY in (vehicle.dismantling_v3 or {}), parts=len(parts), stock_positions=len(stocked),
                stock_quantity=sum(part.quantity for part in stocked), reserved_quantity=sum(part.reserved_quantity for part in parts), completed_sales=sales,
                orders=[dict(number=order.number, status=order.status) for order in waiting if order.status != "shipped"],
                shipped_orders=[order.number for order in waiting if order.status == "shipped"])


def _leave_order(db, order, part_ids, reason):
    """Take the vehicle's lines out of an open order; the other lines keep their reserve."""
    held = bool(orders.reservations(db, order))
    if held:
        orders.action(db, order, "release")
    before = [snapshot(line) for line in orders.lines(db, order)]
    for line in orders.lines(db, order):
        if line.part_id in part_ids:
            line.active = False
    db.flush()
    left = orders.lines(db, order)
    orders.event(db, order, "lines_changed", {"before": before, "after": [snapshot(line) for line in left], "reason": reason})
    if not left:
        orders.action(db, order, "cancel")
    elif held:
        orders.action(db, order, "reserve")


def remove(db, vehicle_id, account_id, *, reason=REASON):
    """One transaction; the caller commits."""
    vehicle = owned(db, Vehicle, vehicle_id, account_id, lock=True)
    if KEY in (vehicle.dismantling_v3 or {}):
        return vehicle.dismantling_v3[KEY]
    waiting = _open_orders(db, vehicle, lock=True)
    shipped = [f"№{order.number}" for order in waiting if order.status == "shipped"]
    if shipped:
        raise HTTPException(409, f"Деталі цього автомобіля вже відправлено покупцю: замовлення {', '.join(shipped)}. "
                                 "Завершіть або скасуйте їх, потім повторіть видалення.")
    part_ids = {part.id for part in _parts(db, vehicle)}
    for order in waiting:
        _leave_order(db, order, part_ids, reason)
    released = written_off = 0
    for part in _parts(db, vehicle, lock=True):
        part.archived = False if part.quantity else part.archived  # an archived card may still hold stock
        if part.reserved_quantity:
            released += part.reserved_quantity
            stock(db, part, StockInput(type="release", quantity=part.reserved_quantity, reason=reason), account_id, _assembly_internal=True)
        if part.quantity:
            written_off += part.quantity
            stock(db, part, StockInput(type="write_off", quantity=part.quantity, reason=reason), account_id, _assembly_internal=True)
        if not part.archived:
            before = snapshot(part)
            part.archived = True
            record(db, account_id, part, "archive", reason, before)
    db.flush()
    before = snapshot(vehicle)
    summary = dict(at=now().isoformat(), vin=vehicle.vin, released_quantity=released, written_off_quantity=written_off,
                   orders=[order.number for order in waiting])
    # The VIN becomes free: the same vehicle can be added again later. The history keeps it here and in the audit.
    vehicle.vin = None
    vehicle.archived = True
    vehicle.dismantling_v3 = {**(vehicle.dismantling_v3 or {}), KEY: summary}
    record(db, account_id, vehicle, "vehicle_remove", reason, before)
    return summary
