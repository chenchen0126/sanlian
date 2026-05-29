# 高满足率数据生成说明

本目录保留 `v0.1.2` 高满足率供应商切换场景的生成逻辑。

当前整合系统已经把这套逻辑接入后端 `POST /runs/generate`：

```json
{
  "run_name": "solver_ready_demo",
  "seed": 42,
  "solver_ready": true,
  "target_fill_rate": 0.93
}
```

前端“业务仿真 -> 数据生成”页默认勾选“高满足率”，点击“生成数据”后会一次性完成：

```text
基础 mock 数据生成
  -> 高满足率供应商切换场景改造
  -> CSV / Excel 导出
  -> MySQL 入库
  -> simulation_run 批次登记
```

因此一般不需要再手工运行本目录脚本。保留该脚本主要用于对照求解器原始数据改造逻辑，或脱离后端单独重建 `solver_part/mock_output_v2`。

生成脚本：

```text
v0_1_2/mock/generate_production_high_fill_supplier_switch_v2.py
```

当前使用的数据目录：

```text
v0_1_2/mock/mock_output_v2/
```

默认执行方式：

```powershell
cd v0_1_2
python mock\generate_production_high_fill_supplier_switch_v2.py
python src\build_inputs.py
python src\solve_lexicographic.py --skip-build-inputs
python src\explain_gaps.py
```

生成逻辑：

```text
1. 清零 Vehicle / Module 起始库存和在途量，避免库存直接满足需求。
2. 在 NOD0001 为每个 vehicle-week 生成专用整车装配资源。
3. 将整车运输固定为 NOD0001 -> NOD0005 -> customer_node_id。
4. 设置 NOD0014 为快速高成本供应商，lead time = 0，purchase_cost = 1500。
5. 设置 NOD0011 为慢速低成本供应商，lead time = 14，purchase_cost = 500。
6. 将装配能力控制在需求量约 93%，使满足率稳定在 90%+，但不变成 100%。
7. 保留多供应商采购分配，使结果中可观察供应商切换和拆分采购。
```

脚本默认对 `mock_output_v2` 原地重建，并会先清理旧的 `HFPD_` / `HFL_` 场景行，避免重复追加。

如果需要从另一套 base v2 数据生成，可以使用：

```powershell
python mock\generate_production_high_fill_supplier_switch_v2.py --source mock_output_v2_base --target mock_output_v2
```
