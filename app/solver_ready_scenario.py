from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pandas as pd


TARGET_PLANT = "NOD0001"
TARGET_WAREHOUSE = "NOD0005"
FAST_SUPPLIER = "NOD0014"
SLOW_SUPPLIER = "NOD0011"
FAST_LEAD_DAYS = 0
SLOW_LEAD_DAYS = 14
FAST_PURCHASE_COST = 1500.0
SLOW_PURCHASE_COST = 500.0
LANE_DAILY_CAPACITY = 1_000_000.0
SUPPLIER_WEEKLY_CAPACITY = 1_000_000.0
DEFAULT_TARGET_FILL_RATE = 0.93


def line_id_for(vehicle_id: str, week: str) -> str:
    return f"HFL_{vehicle_id}_{week.replace('-', '')}"


def _expected_bom_modules(world: Any) -> list[str]:
    bom = world.bill_of_materials
    bom_line = world.bom_line_item
    active_bom_ids = set(bom.loc[bom["status"].astype(str).str.upper().eq("ACTIVE"), "bom_id"].astype(str))
    modules = (
        bom_line.loc[bom_line["bom_id"].astype(str).isin(active_bom_ids), "component_module_id"]
        .dropna()
        .astype(str)
        .unique()
        .tolist()
    )
    return sorted(modules)


def _zero_inventory_and_inbound(world: Any) -> None:
    supply = world.supply.copy()
    if {"object_type", "quantity"}.issubset(supply.columns):
        mask = supply["object_type"].astype(str).str.upper().isin(["VEHICLE", "MODULE"])
        supply.loc[mask, "quantity"] = 0
    world.supply = supply

    inbound = world.fact_inbound_eta.copy()
    if {"object_type", "quantity"}.issubset(inbound.columns):
        mask = inbound["object_type"].astype(str).str.upper().isin(["VEHICLE", "MODULE"])
        inbound.loc[mask, "quantity"] = 0
    world.fact_inbound_eta = inbound

    inventory = world.fact_inventory_snapshot.copy()
    if "snapshot_qty" in inventory.columns:
        inventory["snapshot_qty"] = 0
    world.fact_inventory_snapshot = inventory


def _ensure_production_lines(world: Any, demand_df: pd.DataFrame) -> None:
    line_df = world.production_line.copy()
    if "production_line_id" in line_df.columns:
        line_df = line_df[~line_df["production_line_id"].astype(str).str.startswith("HFL_")].copy()

    rows = []
    pairs = demand_df[["vehicle_id", "week_start"]].drop_duplicates().sort_values(["vehicle_id", "week_start"])
    for _, pair in pairs.iterrows():
        vehicle_id = str(pair["vehicle_id"])
        week = str(pair["week_start"])
        line_id = line_id_for(vehicle_id, week)
        rows.append(
            {
                "production_line_id": line_id,
                "line_code": line_id,
                "line_name": f"High-fill assembly {vehicle_id} {week}",
                "plant_node_id": TARGET_PLANT,
                "line_type": "FINAL_ASSEMBLY",
                "status": "ACTIVE",
            }
        )
    world.production_line = pd.concat([line_df, pd.DataFrame(rows)], ignore_index=True)


def _upsert_lane(lane_df: pd.DataFrame, from_node: str, to_node: str, lead_days: int, mode: str, lane_id: str) -> pd.DataFrame:
    mask = (lane_df["from_node"].astype(str) == from_node) & (lane_df["to_node"].astype(str) == to_node)
    if mask.any():
        lane_df.loc[mask, "lane_id"] = lane_id
        lane_df.loc[mask, "lead_time_days"] = lead_days
        lane_df.loc[mask, "capacity_per_day"] = LANE_DAILY_CAPACITY
        lane_df.loc[mask, "transport_mode"] = mode
        lane_df.loc[mask, "feasible_flag"] = True
        return lane_df

    row = {
        "dim_lane_reachability_id": f"HFPD_LANE_DIM_{len(lane_df) + 1:05d}",
        "lane_id": lane_id,
        "from_node": from_node,
        "to_node": to_node,
        "lead_time_days": lead_days,
        "capacity_per_day": LANE_DAILY_CAPACITY,
        "transport_mode": mode,
        "feasible_flag": True,
    }
    return pd.concat([lane_df, pd.DataFrame([row])], ignore_index=True)


def _build_lanes(world: Any, demand_df: pd.DataFrame) -> None:
    lane_df = world.dim_lane_reachability.copy()
    if "lane_id" in lane_df.columns:
        lane_df = lane_df[~lane_df["lane_id"].astype(str).str.startswith("HFPD_")].copy()
    if "dim_lane_reachability_id" in lane_df.columns:
        lane_df = lane_df[~lane_df["dim_lane_reachability_id"].astype(str).str.startswith("HFPD_")].copy()
    if "feasible_flag" in lane_df.columns:
        lane_df["feasible_flag"] = True
    if "capacity_per_day" in lane_df.columns:
        lane_df["capacity_per_day"] = LANE_DAILY_CAPACITY

    lane_df = _upsert_lane(lane_df, TARGET_PLANT, TARGET_WAREHOUSE, 0, "TRUCK", "HFPD_PW_0001")
    lane_df = _upsert_lane(lane_df, FAST_SUPPLIER, TARGET_PLANT, FAST_LEAD_DAYS, "TRUCK", "HFPD_FAST_SP")
    lane_df = _upsert_lane(lane_df, SLOW_SUPPLIER, TARGET_PLANT, SLOW_LEAD_DAYS, "TRUCK", "HFPD_SLOW_SP")
    for customer in sorted(demand_df["customer_node_id"].dropna().astype(str).unique()):
        lane_df = _upsert_lane(lane_df, TARGET_WAREHOUSE, customer, 0, "TRUCK", f"HFPD_WC_{customer}")
    world.dim_lane_reachability = lane_df


def _build_capacity(world: Any, demand_df: pd.DataFrame, target_fill_rate: float) -> None:
    cap = world.fact_capacity_week.copy()
    if "production_line_id" in cap.columns:
        cap = cap[~cap["production_line_id"].astype(str).str.startswith("HFL_")].copy()
    if "fact_capacity_week_id" in cap.columns:
        cap = cap[~cap["fact_capacity_week_id"].astype(str).str.startswith("HFPD_FCW_")].copy()

    if "weekly_capacity_qty" in cap.columns:
        cap["weekly_capacity_qty"] = 0
    if "weekly_available_hours" in cap.columns:
        cap["weekly_available_hours"] = 0

    demand_by_vehicle_week = (
        demand_df.assign(qty=pd.to_numeric(demand_df["qty"], errors="coerce").fillna(0.0))
        .groupby(["vehicle_id", "week_start"], as_index=False)["qty"]
        .sum()
    )
    rows = []
    for idx, row in enumerate(demand_by_vehicle_week.itertuples(index=False), start=1):
        vehicle_id = str(row.vehicle_id)
        week = str(row.week_start)
        demand_qty = float(row.qty)
        weekly_capacity = max(1, math.ceil(demand_qty * target_fill_rate))
        rows.append(
            {
                "fact_capacity_week_id": f"HFPD_FCW_{idx:05d}",
                "production_line_id": line_id_for(vehicle_id, week),
                "plant_node_id": TARGET_PLANT,
                "target_object_type": "Vehicle",
                "target_ref_id": vehicle_id,
                "week_start": week,
                "weekly_available_hours": 168,
                "weekly_capacity_qty": weekly_capacity,
                "yield_rate": 1.0,
            }
        )
    world.fact_capacity_week = pd.concat([cap, pd.DataFrame(rows)], ignore_index=True)

    dpr = world.dim_product_location_resource.copy()
    if "production_line_id" in dpr.columns:
        dpr = dpr[~dpr["production_line_id"].astype(str).str.startswith("HFL_")].copy()
    if "dim_product_location_resource_id" in dpr.columns:
        dpr = dpr[~dpr["dim_product_location_resource_id"].astype(str).str.startswith("HFPD_DPR_")].copy()

    dpr_rows = []
    pairs = demand_df[["vehicle_id", "week_start"]].drop_duplicates().sort_values(["vehicle_id", "week_start"])
    for idx, (_, pair) in enumerate(pairs.iterrows(), start=1):
        vehicle_id = str(pair["vehicle_id"])
        week = str(pair["week_start"])
        dpr_rows.append(
            {
                "dim_product_location_resource_id": f"HFPD_DPR_{idx:05d}",
                "vehicle_id": vehicle_id,
                "node_id": TARGET_PLANT,
                "production_line_id": line_id_for(vehicle_id, week),
                "line_type": "FINAL_ASSEMBLY",
                "daily_capacity": 9999,
                "feasible_flag": True,
            }
        )
    world.dim_product_location_resource = pd.concat([dpr, pd.DataFrame(dpr_rows)], ignore_index=True)


def _build_supplier_capacity(world: Any, module_ids: list[str], weeks: list[str]) -> None:
    supplier = world.supplier_capacity_week.copy()
    supplier = supplier[
        ~(
            supplier["supplier_node_id"].astype(str).isin([FAST_SUPPLIER, SLOW_SUPPLIER])
            & supplier["receiving_node_id"].astype(str).eq(TARGET_PLANT)
            & supplier["module_id"].astype(str).isin(module_ids)
        )
    ].copy()

    rows = []
    idx = 1
    for module_id in module_ids:
        for week in weeks:
            rows.append(
                {
                    "supplier_capacity_week_id": f"HFPD_SCW_FAST_{idx:05d}",
                    "supplier_node_id": FAST_SUPPLIER,
                    "module_id": module_id,
                    "receiving_node_id": TARGET_PLANT,
                    "week_start": week,
                    "cap_qty": SUPPLIER_WEEKLY_CAPACITY,
                    "procurement_lead_time_days": FAST_LEAD_DAYS,
                    "source_flag": "prod_highfill_fast",
                }
            )
            rows.append(
                {
                    "supplier_capacity_week_id": f"HFPD_SCW_SLOW_{idx:05d}",
                    "supplier_node_id": SLOW_SUPPLIER,
                    "module_id": module_id,
                    "receiving_node_id": TARGET_PLANT,
                    "week_start": week,
                    "cap_qty": SUPPLIER_WEEKLY_CAPACITY,
                    "procurement_lead_time_days": SLOW_LEAD_DAYS,
                    "source_flag": "prod_highfill_slow",
                }
            )
            idx += 1
    world.supplier_capacity_week = pd.concat([supplier, pd.DataFrame(rows)], ignore_index=True)


def _build_costs(world: Any, module_ids: list[str]) -> None:
    cost = world.cost_profit_proxy.copy()
    if {"module_id", "supplier_node_id"}.issubset(cost.columns):
        cost = cost[
            ~(
                cost["module_id"].astype(str).isin(module_ids)
                & cost["supplier_node_id"].astype(str).isin([FAST_SUPPLIER, SLOW_SUPPLIER])
            )
        ].copy()

    rows = []
    for idx, module_id in enumerate(module_ids, start=1):
        rows.append(
            {
                "cost_profit_proxy_id": f"HFPD_CPP_FAST_{idx:05d}",
                "vehicle_id": None,
                "module_id": module_id,
                "supplier_node_id": FAST_SUPPLIER,
                "lane_id": "HFPD_FAST_SP",
                "purchase_cost": FAST_PURCHASE_COST,
                "production_cost": None,
                "transport_cost": 0.0,
                "holding_cost": None,
                "profit_score": None,
                "version": "prod_highfill_switch",
            }
        )
        rows.append(
            {
                "cost_profit_proxy_id": f"HFPD_CPP_SLOW_{idx:05d}",
                "vehicle_id": None,
                "module_id": module_id,
                "supplier_node_id": SLOW_SUPPLIER,
                "lane_id": "HFPD_SLOW_SP",
                "purchase_cost": SLOW_PURCHASE_COST,
                "production_cost": None,
                "transport_cost": 0.0,
                "holding_cost": None,
                "profit_score": None,
                "version": "prod_highfill_switch",
            }
        )
    world.cost_profit_proxy = pd.concat([cost, pd.DataFrame(rows)], ignore_index=True)


def apply_high_fill_supplier_switch(world: Any, target_fill_rate: float = DEFAULT_TARGET_FILL_RATE) -> dict[str, Any]:
    if not 0.0 < float(target_fill_rate) <= 1.0:
        raise ValueError("target_fill_rate must be in (0, 1].")

    demand = world.fact_demand_week.copy()
    vehicle_ids = sorted(demand["vehicle_id"].dropna().astype(str).unique().tolist())
    weeks = sorted(demand["week_start"].dropna().astype(str).unique().tolist())
    module_ids = _expected_bom_modules(world)

    _zero_inventory_and_inbound(world)
    _ensure_production_lines(world, demand)
    _build_lanes(world, demand)
    _build_capacity(world, demand, float(target_fill_rate))
    _build_supplier_capacity(world, module_ids, weeks)
    _build_costs(world, module_ids)

    return {
        "scenario_profile": "production_high_fill_supplier_switch",
        "target_fill_rate": float(target_fill_rate),
        "target_plant": TARGET_PLANT,
        "target_warehouse": TARGET_WAREHOUSE,
        "fast_supplier": FAST_SUPPLIER,
        "slow_supplier": SLOW_SUPPLIER,
        "fast_lead_days": FAST_LEAD_DAYS,
        "slow_lead_days": SLOW_LEAD_DAYS,
        "fast_purchase_cost": FAST_PURCHASE_COST,
        "slow_purchase_cost": SLOW_PURCHASE_COST,
        "vehicle_count": len(vehicle_ids),
        "module_count": len(module_ids),
        "week_count": len(weeks),
    }


def write_manifest(output_dir: Path, metadata: dict[str, Any]) -> Path:
    manifest_path = output_dir / "PRODUCTION_HIGH_FILL_SWITCH_MANIFEST.txt"
    text = f"""Production-driven high-fill supplier-switch scenario
============================================================

Core design:
  - Vehicle/Module initial and inbound quantities are set to 0.
  - Dedicated assembly resources are added at plant {metadata['target_plant']} for every vehicle-week demand.
  - Vehicle flow is constrained through {metadata['target_plant']} -> {metadata['target_warehouse']} -> customer nodes.
  - Supplier {metadata['fast_supplier']} is fast and expensive: lead_time_days={metadata['fast_lead_days']}, purchase_cost={metadata['fast_purchase_cost']}.
  - Supplier {metadata['slow_supplier']} is slow and cheap: lead_time_days={metadata['slow_lead_days']}, purchase_cost={metadata['slow_purchase_cost']}.
  - Assembly capacity is capped at about {metadata['target_fill_rate']:.1%} of vehicle-week demand.
  - The resulting data is intended to show high fill rate plus supplier switching/split procurement in the solver.

Generated scope:
  vehicles={metadata['vehicle_count']}
  modules={metadata['module_count']}
  weeks={metadata['week_count']}
"""
    manifest_path.write_text(text, encoding="utf-8")
    return manifest_path
