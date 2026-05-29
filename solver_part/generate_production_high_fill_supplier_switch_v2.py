from __future__ import annotations

import argparse
import math
import shutil
from pathlib import Path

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


def read_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Required mock CSV not found: {path}")
    return pd.read_csv(path, encoding="utf-8-sig")


def write_csv(df: pd.DataFrame, path: Path) -> None:
    df.to_csv(path, index=False, encoding="utf-8-sig")


def copy_source_if_needed(source: Path, target: Path) -> None:
    """Optionally copy a base v2 dataset, then patch it into the high-fill scenario."""
    if source.resolve() == target.resolve():
        return
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        dest = target / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)


def line_id_for(vehicle_id: str, week: str) -> str:
    return f"HFL_{vehicle_id}_{week.replace('-', '')}"


def expected_bom_modules(target: Path) -> list[str]:
    bom = read_csv(target / "bill_of_materials.csv")
    bom_line = read_csv(target / "bom_line_item.csv")
    active_bom_ids = set(bom.loc[bom["status"].astype(str).str.upper().eq("ACTIVE"), "bom_id"].astype(str))
    modules = (
        bom_line.loc[bom_line["bom_id"].astype(str).isin(active_bom_ids), "component_module_id"]
        .dropna()
        .astype(str)
        .unique()
        .tolist()
    )
    return sorted(modules)


def zero_inventory_and_inbound(target: Path) -> None:
    supply_path = target / "supply.csv"
    supply = read_csv(supply_path)
    if {"object_type", "quantity"}.issubset(supply.columns):
        mask = supply["object_type"].astype(str).str.upper().isin(["VEHICLE", "MODULE"])
        supply.loc[mask, "quantity"] = 0
    write_csv(supply, supply_path)

    inbound_path = target / "fact_inbound_eta.csv"
    if inbound_path.exists():
        inbound = read_csv(inbound_path)
        if {"object_type", "quantity"}.issubset(inbound.columns):
            mask = inbound["object_type"].astype(str).str.upper().isin(["VEHICLE", "MODULE"])
            inbound.loc[mask, "quantity"] = 0
        write_csv(inbound, inbound_path)


def ensure_production_lines(target: Path, demand_df: pd.DataFrame) -> None:
    line_path = target / "production_line.csv"
    line_df = read_csv(line_path)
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
    line_df = pd.concat([line_df, pd.DataFrame(rows)], ignore_index=True)
    write_csv(line_df, line_path)


def upsert_lane(lane_df: pd.DataFrame, from_node: str, to_node: str, lead_days: int, mode: str, lane_id: str) -> pd.DataFrame:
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


def build_lanes(target: Path, demand_df: pd.DataFrame) -> None:
    lane_path = target / "dim_lane_reachability.csv"
    lane_df = read_csv(lane_path)
    if "lane_id" in lane_df.columns:
        lane_df = lane_df[~lane_df["lane_id"].astype(str).str.startswith("HFPD_")].copy()
    if "dim_lane_reachability_id" in lane_df.columns:
        lane_df = lane_df[~lane_df["dim_lane_reachability_id"].astype(str).str.startswith("HFPD_")].copy()
    if "feasible_flag" in lane_df.columns:
        lane_df["feasible_flag"] = True
    if "capacity_per_day" in lane_df.columns:
        lane_df["capacity_per_day"] = LANE_DAILY_CAPACITY

    lane_df = upsert_lane(lane_df, TARGET_PLANT, TARGET_WAREHOUSE, 0, "TRUCK", "HFPD_PW_0001")
    lane_df = upsert_lane(lane_df, FAST_SUPPLIER, TARGET_PLANT, FAST_LEAD_DAYS, "TRUCK", "HFPD_FAST_SP")
    lane_df = upsert_lane(lane_df, SLOW_SUPPLIER, TARGET_PLANT, SLOW_LEAD_DAYS, "TRUCK", "HFPD_SLOW_SP")
    for customer in sorted(demand_df["customer_node_id"].dropna().astype(str).unique()):
        lane_df = upsert_lane(lane_df, TARGET_WAREHOUSE, customer, 0, "TRUCK", f"HFPD_WC_{customer}")
    write_csv(lane_df, lane_path)


def build_capacity(target: Path, demand_df: pd.DataFrame, target_fill_rate: float) -> None:
    capacity_path = target / "fact_capacity_week.csv"
    cap = read_csv(capacity_path)
    if "production_line_id" in cap.columns:
        cap = cap[~cap["production_line_id"].astype(str).str.startswith("HFL_")].copy()
    if "fact_capacity_week_id" in cap.columns:
        cap = cap[~cap["fact_capacity_week_id"].astype(str).str.startswith("HFPD_FCW_")].copy()

    # Force fulfillment to be driven by the generated high-fill assembly resources.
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
    cap = pd.concat([cap, pd.DataFrame(rows)], ignore_index=True)
    write_csv(cap, capacity_path)

    dpr_path = target / "dim_product_location_resource.csv"
    if dpr_path.exists():
        dpr = read_csv(dpr_path)
    else:
        dpr = pd.DataFrame(columns=["dim_product_location_resource_id", "vehicle_id", "node_id", "production_line_id", "line_type", "daily_capacity", "feasible_flag"])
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
    dpr = pd.concat([dpr, pd.DataFrame(dpr_rows)], ignore_index=True)
    write_csv(dpr, dpr_path)


def build_supplier_capacity(target: Path, module_ids: list[str], weeks: list[str]) -> None:
    supplier_path = target / "supplier_capacity_week.csv"
    supplier = read_csv(supplier_path)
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
    supplier = pd.concat([supplier, pd.DataFrame(rows)], ignore_index=True)
    write_csv(supplier, supplier_path)


def build_costs(target: Path, module_ids: list[str]) -> None:
    cost_path = target / "cost_profit_proxy.csv"
    cost = read_csv(cost_path)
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
                "vehicle_id": "",
                "module_id": module_id,
                "supplier_node_id": FAST_SUPPLIER,
                "lane_id": "HFPD_FAST_SP",
                "purchase_cost": FAST_PURCHASE_COST,
                "production_cost": "",
                "transport_cost": 0.0,
                "holding_cost": "",
                "profit_score": "",
                "version": "prod_highfill_switch",
            }
        )
        rows.append(
            {
                "cost_profit_proxy_id": f"HFPD_CPP_SLOW_{idx:05d}",
                "vehicle_id": "",
                "module_id": module_id,
                "supplier_node_id": SLOW_SUPPLIER,
                "lane_id": "HFPD_SLOW_SP",
                "purchase_cost": SLOW_PURCHASE_COST,
                "production_cost": "",
                "transport_cost": 0.0,
                "holding_cost": "",
                "profit_score": "",
                "version": "prod_highfill_switch",
            }
        )
    cost = pd.concat([cost, pd.DataFrame(rows)], ignore_index=True)
    write_csv(cost, cost_path)


def write_manifest(target: Path, module_count: int, vehicle_count: int, week_count: int, target_fill_rate: float) -> None:
    text = f"""Production-driven high-fill supplier-switch v0.1.2 scenario
============================================================

Dataset directory:
  v0_1_2/mock/mock_output_v2

Generation script:
  v0_1_2/mock/generate_production_high_fill_supplier_switch_v2.py

Core design:
  - Vehicle fulfillment is driven by module procurement + vehicle assembly + plant-to-warehouse + warehouse-to-customer flow.
  - Existing Vehicle/Module initial and inbound quantities are set to 0 so stock does not trivially satisfy demand.
  - Dedicated assembly resources are added at plant {TARGET_PLANT} for every demand vehicle-week.
  - All demand vehicles ship from plant {TARGET_PLANT} to warehouse {TARGET_WAREHOUSE}, then to customer nodes.
  - Supplier {FAST_SUPPLIER} is fast but expensive: lead_time_days={FAST_LEAD_DAYS}, purchase_cost={FAST_PURCHASE_COST}.
  - Supplier {SLOW_SUPPLIER} is slow but cheap: lead_time_days={SLOW_LEAD_DAYS}, purchase_cost={SLOW_PURCHASE_COST}.
  - Early demand weeks require fast supplier procurement because slow supplier arrivals are too late.
  - Later demand weeks can switch to the slow supplier because orders placed earlier can arrive in time.
  - Vehicle assembly capacity is capped at about {target_fill_rate:.1%} of vehicle-week demand to keep total fill rate in the 90%+ range.

Generated scope:
  vehicles={vehicle_count}
  modules={module_count}
  weeks={week_count}

Expected solve behavior:
  - total fill rate around 93%
  - weighted fill rate around 95%
  - production_qty equals matched_qty
  - plant_to_warehouse transfer equals matched_qty
  - warehouse_to_customer transfer equals matched_qty
  - procurement uses both {FAST_SUPPLIER} and {SLOW_SUPPLIER}
  - supplier switching is visible in procurement_plan.csv and supplier_allocation_diagnostics.csv
"""
    (target / "PRODUCTION_HIGH_FILL_SWITCH_MANIFEST.txt").write_text(text, encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate v0.1.2 production-driven high-fill supplier-switch mock data.")
    parser.add_argument("--source", default="mock_output_v2", help="Source directory under v0_1_2/mock. If equal to target, patch in place.")
    parser.add_argument("--target", default="mock_output_v2", help="Target directory under v0_1_2/mock.")
    parser.add_argument("--target-fill-rate", type=float, default=DEFAULT_TARGET_FILL_RATE, help="Approximate assembly-driven fill-rate target.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    mock_root = Path(__file__).resolve().parent
    source = (mock_root / args.source).resolve()
    target = (mock_root / args.target).resolve()
    if not source.exists():
        raise FileNotFoundError(f"Source mock directory not found: {source}")
    if not 0.0 < float(args.target_fill_rate) <= 1.0:
        raise ValueError("--target-fill-rate must be in (0, 1].")

    copy_source_if_needed(source, target)
    demand = read_csv(target / "fact_demand_week.csv")
    vehicle_ids = sorted(demand["vehicle_id"].dropna().astype(str).unique().tolist())
    weeks = sorted(demand["week_start"].dropna().astype(str).unique().tolist())
    module_ids = expected_bom_modules(target)

    zero_inventory_and_inbound(target)
    ensure_production_lines(target, demand)
    build_lanes(target, demand)
    build_capacity(target, demand, float(args.target_fill_rate))
    build_supplier_capacity(target, module_ids, weeks)
    build_costs(target, module_ids)
    write_manifest(target, len(module_ids), len(vehicle_ids), len(weeks), float(args.target_fill_rate))

    print(f"Generated production high-fill supplier-switch dataset: {target}")
    print(f"Plant={TARGET_PLANT}, warehouse={TARGET_WAREHOUSE}, fast={FAST_SUPPLIER}, slow={SLOW_SUPPLIER}")
    print("Next: run python src/build_inputs.py, then python src/solve_lexicographic.py --skip-build-inputs")


if __name__ == "__main__":
    main()
