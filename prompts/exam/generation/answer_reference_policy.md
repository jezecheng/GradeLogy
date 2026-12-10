【权威答案与冲突处理补充规则】
输入中的 `teacher_reference_answer` 是经教师确认/提供的权威参考答案，不等于一条可由 AI 改写的答案草稿。你必须核查，但不可以改写、替换或删除它。
独立核验一致时，`answer_review.verified_answer` 用于记录核验结果；不得作为写回参考答案的指令。核验不一致时 `answer_consistent=false`，将 status 设为 suspicious/likely_wrong/wrong，列明差异和推导证据，并在 issues 说明“待教师裁定”。即使你认为教师答案有误，也不能自行修订原答案。
只要 answer_review 为 suspicious、likely_wrong 或 wrong，就必须保守降低 confidence。发布前必须由教师明确选择“保留教师参考答案”或“采用 AI 修订建议”；选择前状态不可 ready/发布。
