# 数据字典

版本 `kb-2026.11.18`。试点城市为北京。全部记录 `source=DEMO`，不能当作抖音实时库存或成交价。

## Store 门店

| 字段 | 说明 |
| --- | --- |
| store_id | 分店主键。`S001` 状态为 `demo_only`，不会被推荐 |
| branch_name / brand | 分店名 / 品牌。同品牌多家分店必须消歧 |
| city / district / business_area | 城市、区和商圈 |
| category / subcategory | `dining` 或 `entertainment`，外加菜系或业态 |
| address / lng / lat / coord_system | 地址和坐标。距离计算前统一到 GCJ-02 |
| price_min_fen / price_max_fen | 人均下限和上限，单位分，不能为负 |
| price_basis | 本库门店价格口径为人均 |
| price_conflict | 真表示价格来源冲突，不能当作已核实预算 |
| spicy_level | `none` / `medium` / `high`。不吃辣时排除后两者 |
| status | `on` 可推荐，`off` 下架，`demo_only` 只作样例 |
| ratings | 按平台分列，禁止合并成一个平均分 |
| updated_at | 超过 24 小时标记需复核 |

## Package 套餐

| 字段 | 说明 |
| --- | --- |
| package_id / store_id | 套餐属于唯一分店，不跨店拼接 |
| price_fen | 套餐总价，单位分 |
| party_min / party_max | 适用人数。缺失时不靠菜品数推断 |
| valid_until / status | 过期或非 `on` 不推荐 |
| reservation_required | 是否写明要预约 |
| surcharge_note | 空表示附加费未核实，不等于免费 |
| weekend_blocked | 周末和法定节假日不可用 |
| purchase_url | 首期为空。未接入授权购买渠道 |

## Rating / Evidence / FAQ / Ranking

评分按平台、满分、样本量和统计周期分开存放。证据用 `evidence_id` 挂到门店、套餐、FAQ 或榜单，来源类型为 DEMO。

FAQ 含标准问法、同义问、适用范围和版本。榜单必须带抓取时间；`published_at` 为空时展示“时效未知”，不把抓取时间当成发布时间。

## 会话槽位

`city`、`location`、`category`、`subcategory`、`people`、`budget_value`、`budget_type`、`radius_m`、`preferences`、`exclusions`、`visit_time`。

长期偏好只保存用户明确同意的忌口或场景标签，不保存坐标。删除后新会话不再读取。
