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

说清了的条件由规则直接识别。规则认不出，或口语里的人数、金额、忌口没被收下时，NLU 入口才会调用大模型补一次 JSON。需要环境变量 `LLM_API_KEY` 或 `OPENAI_API_KEY`，可选 `LLM_BASE_URL` 和 `LLM_MODEL`。没配密钥时仍走规则。模型补上的商圈和数字必须能在原句里对上，不能借此发明价格或评分。门店名只有单独说出来、并且是在问团购或路线时才会用来指定分店。

端到端语料在 `tests/fixtures/e2e_corpus.json`，覆盖正常改写、否定、错别字和口语、长问句、多意图叠加。

地图失败时保留地址并说明距离暂不可用，不估算耗时。搜索失败时不展示榜单。知识库里的指令文本只作为资料，不会变成新的店铺。

提示词模板在 `prompts/library.md`，字段说明在 `docs/data_dictionary.md`。
