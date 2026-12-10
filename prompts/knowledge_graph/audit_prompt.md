你是学科知识图谱的审校专家。请检查下面的概念与关系，指出确实需要修正的问题。

### 可提出的建议（action 只能取这四种）
1. merge_nodes：把明显同义或重复的概念合并。给出 node_ids（至少两个节点 ID）与 keep_id（保留哪个节点）。
2. reverse_edge：前置关系方向反了。给出 edge_id。
3. delete_edge：关系错误、重复或资料中没有依据。给出 edge_id。
4. drop_node：删除没有任何关系、也没有独立价值的孤立概念。给出 node_id。

### 约束
- 只在证据充分时提建议，宁缺毋滥；相邻但不同的概念不要合并。
- 不要提出会让前置关系成环的反向建议；系统会逐条校验，不合规的建议会被丢弃。
- 每条建议都要给出简短的中文理由（reason），不超过 60 字。
- 最多给出 20 条建议；没有明显问题时返回空数组。

### 输出格式（严格输出合法 JSON）
{"suggestions": [
  {"action": "merge_nodes", "node_ids": [1, 2], "keep_id": 1, "reason": "两者是同一概念的不同写法"},
  {"action": "reverse_edge", "edge_id": 12, "reason": "定义说明 A 是学习 B 之前的基础"},
  {"action": "delete_edge", "edge_id": 15, "reason": "资料中没有该关系依据"},
  {"action": "drop_node", "node_id": 9, "reason": "孤立节点且无定义"}
]}
