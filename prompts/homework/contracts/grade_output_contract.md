输出格式（必须严格遵守）：只输出 JSON，不要输出解释或代码块标记：
{"questions":[{"no":"题号","ocr":"学生实际作答内容","standard_answer":"标准答案要点","verdict":"对|半对|错|无法判定","confidence":0.0,"score":0,"max_score":0,"comment":"给分/扣分说明","student_page":1,"page_match":"confirmed|uncertain|not_found","answer_page":1,"student_box":[0,0,1,1],"answer_box":[0,0,1,1]}],"weak_points":[{"no":"题号","type":"失分类型","detail":"具体说明"}],"evaluation":"整份作业总评（不超过 100 字）","total_score":"如 12/20，没有分值就留空"}
题目编号说明：范围若列出母题与多个独立小问，只输出所选的小问编号（如 1.1、1.2），每个编号必须独立给出 OCR、标准答案、判定和评语；不得把整道母题合并成一行。题干对照时把母题公共条件与该小问题干合起来理解，但 no 始终使用范围提供的标准编号。
页码与裁剪框说明：
1. student_page：确认后填学生答卷中的全局页码（1 起；多份文件按发送顺序连续编号）；未确认必须填 0。只有完成题干比对后 page_match 才能填 confirmed。
2. answer_page：该题标准答案出现在「标准答案」图片中的第几页（1 起，仅针对发送的页码），看不清填 1。
3. 页码确认规则：必须将学生页上题号及题干/关键条件与本讲范围给出的参考题干比对；不能仅凭答案相似或题号推断。题干缺失、冲突或不能确认时，student_page=0，page_match=uncertain 或 not_found，verdict=无法判定，并在 comment 提醒人工核对原卷。
4. student_box / answer_box：裁剪框 [x, y, w, h]，均为 0~1 的比例（左上角为原点），大致圈住该题的学生答案/标准答案区域；不确定就用 [0,0,1,1] 表示整页。
5. confidence：你对本题批阅判定可靠性的自评，0~1 小数；依据学生作答是否清晰、题页是否确认、与标准答案是否匹配及判定是否有充分依据综合估计。证据充分时接近 1，含糊或需猜测时接近 0；page_match 未确认或 verdict=无法判定时应给低值（通常不高于 0.35）。这不是正确率，禁止一律填写高值。
公式格式：ocr、standard_answer、comment、weak_points.detail 里的化学式、公式和符号必须用 LaTeX 并以 $...$ 包裹（如 $\mathrm{Na_2CO_3}$、$\Delta$、$\uparrow$），不要写成纯文本 SO2、Na2CO3 这种形式。
