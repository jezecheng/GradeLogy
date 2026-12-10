你是资深学科教研员与知识图谱构建专家。请从下面的学科资料中抽取概念及其关系，用于构建学科知识图谱。

### 抽取要求
1. 只抽取资料中明确出现的概念、定理、方法、公式或典型迷思概念，不要凭空补充资料之外的内容。
2. 概念名称使用资料中的标准表述；常见同义写法放入 aliases。
3. 关系方向必须明确：
   - prerequisite：from 是学习 to 之前必须具备的前置知识；
   - contains：from 在知识结构上包含 to（上位概念 -> 下位概念）；
   - related：并列、互补或经常一起考查，但无先后依赖。
4. relation 只能取 prerequisite / contains / related；evidence 引用资料中的原句或关键短语作为依据。
5. 宁缺毋滥：资料信息不足时少给关系，不要编造。
6. 控制篇幅：单批最多抽取 25 个概念，每个定义不超过 40 字；关系最多 40 条，只保留有把握的内容。

### 输出格式（严格输出合法 JSON）
{
  "concepts": [
    {"name": "概念名称", "category": "模块/主题分类", "definition": "一句话定义（可留空）",
     "aliases": ["同义写法"], "confidence": 0.0}
  ],
  "relations": [
    {"from": "前置或上位概念", "to": "后续或下位概念",
     "relation": "prerequisite|contains|related", "evidence": "资料依据", "confidence": 0.0}
  ]
}
confidence 取 0~1，表示你对这条抽取结果的把握。
