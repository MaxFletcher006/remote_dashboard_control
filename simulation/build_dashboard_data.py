"""Builds frontend/energy/data.json for the web dashboard from the simulation files.

    python simulation/build_dashboard_data.py

Standard library only. Repeats the notebook's arithmetic and stops with an error if the
result differs from the notebook's own export (web_data/), so the page and the simulation
cannot drift apart unnoticed.
"""
import csv
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "frontend" / "energy" / "data.json"
LIGHT_ROOMS = ("207", "302")


def num(v):
    return float(v) if v and v.strip() else None


def load_rooms():
    rooms = []
    with open(HERE / "building_8_equipments.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            pcs = int(num(r["Компьютерын тоо"]) or 0)
            total_pc_w = num(r["Компьютерын чадал /Вт/"])      # wattage of all PCs in the room
            rooms.append({
                "building": r["Хичээлийн байр"].strip(),
                "room": r["Өрөөний дугаар"].strip(),
                "pcs": pcs,
                "pc_w": total_pc_w / pcs if total_pc_w is not None and pcs else None,
                "lights": int(num(r["Гэрлийн тоо"]) or 0),
                "projectors": int(num(r["Проектор / Дэлгэцний тоо"]) or 0),
                "projector_w": num(r["Проектор / Дэлгэцний чадал /Вт/"]),
            })
    return rooms


def load_lights():
    """Hours the light was on, per room, day and clock hour (sample-and-hold, as in the notebook)."""
    out, on_total, span_total, days = [], 0.0, 0.0, set()
    for room in LIGHT_ROOMS:
        rows = json.loads((HERE / "raw_data" / f"light_data_{room}.json").read_text(encoding="utf-8"))
        s = sorted((datetime.fromisoformat(f"{x['date']} {x['time']}"), x["isLightOn"]) for x in rows)
        grid = {}
        for t, on in s:
            days.add(t.date())
            cell = grid.setdefault(t.date().isoformat(), {}).setdefault(t.hour, [0, 0])
            cell[0] += on
            cell[1] += 1
        on_h = sum((b[0] - a[0]).total_seconds() for a, b in zip(s, s[1:]) if a[1]) / 3600
        span_h = (s[-1][0] - s[0][0]).total_seconds() / 3600
        on_total += on_h
        span_total += span_h
        out.append({
            "room": room, "on_hours": on_h, "span_hours": span_h,
            "days": [{"date": d, "hours": [grid[d].get(h) for h in range(24)]} for d in sorted(grid)],
        })
    return out, on_total / len(days), on_total / span_total * 24


def main():
    rooms = load_rooms()
    lights, sim_hours, room_hours = load_lights()
    exported = json.loads((HERE / "web_data" / "energy_dashboard_data.json").read_text(encoding="utf-8"))
    meta, totals = exported["room_consumption"]["metadata"], exported["room_consumption"]["totals"]

    kw = sum(r["pcs"] * (r["pc_w"] if r["pc_w"] is not None else meta["dell_avg_wattage_w"])
             + r["lights"] * meta["light_wattage_w"]
             + r["projectors"] * (r["projector_w"] if r["projector_w"] is not None else meta["projector_wattage_w"])
             for r in rooms) / 1000
    for name, mine, theirs, tol in (
        ("room_power_kw", kw, totals["room_power_kw"], 0.001),
        ("hours per day", sim_hours, meta["avg_lights_on_hours_per_day"], 0.001),
        ("yearly_kwh", kw * sim_hours * 365, totals["yearly_kwh"], 0.1),
    ):
        if abs(mine - theirs) > tol:
            raise SystemExit(f"{name}: computed {mine}, but the notebook exported {theirs}. Re-run the notebook.")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "defaults": {
            "hours": sim_hours, "hours_per_room": room_hours,
            "pc_w": meta["dell_avg_wattage_w"], "light_w": meta["light_wattage_w"],
            "projector_w": meta["projector_wattage_w"],
            "tariff": meta["tariff_mnt_per_kwh"], "co2": meta["co2_factor_kg_per_kwh"],
        },
        "rooms": rooms, "lights": lights,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"OK: {len(rooms)} rooms, {kw:.2f} kW, {kw * sim_hours * 365:,.2f} kWh/year -> {OUT}")


if __name__ == "__main__":
    main()
