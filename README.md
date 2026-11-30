# 本地生活智能推荐

面向餐饮和休闲娱乐的推荐助手。用户用自然语言说位置、人数、预算和忌口，系统完成门店筛选、套餐比较、评价归纳和直线距离查询。

试点城市是北京。门店、价格、评分和榜单都是已维护的演示数据，来源标记为 DEMO，不是抖音实时库存或成交价。

## 运行

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000 。

验收对话可以直接按这五句发送：

1. 三里屯附近，两人吃饭，人均 100，不吃辣
2. 便宜一点，人均 80
3. 第二家有团购吗
4. 改成 4 个人，300 以内
5. 是总价，怎么去

## 测试

```powershell
.venv\Scripts\python -m pytest -q
```

## 实现对应

金额、人数、有效期、半径和排序在 `app/engine.py` 里用确定性规则完成。缺失评分会从权重里拿掉，不会当成 0 分。预算没有写明是人均还是总价时会先追问，不会沿用上一轮口径。

地图失败时保留地址并说明距离暂不可用，不估算耗时。搜索失败时不展示榜单。知识库里的指令文本只作为资料，不会变成新的店铺。

提示词模板在 `prompts/library.md`，字段说明在 `docs/data_dictionary.md`。
