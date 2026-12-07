学生错题复习上手指南 — TeXPage 使用说明

1. 在 TeXPage 创建项目，上传 student-review-texpage.zip 并解压。
2. 主文件选择 main.tex。
3. 编译器选择 XeLaTeX（不要选择 pdfLaTeX）。
4. 点击编译；目录页首次可能不完整，再编译一次即可。
5. 下载生成的 PDF。

压缩包应保持以下结构：
main.tex
README.txt
images/student-review/*.png  （13 张截图）

不要只上传 main.tex，否则图片会提示找不到。
中文使用 TeX Live 自带的 Fandol 字体，不需要上传字体。
若出现 ctex/fontset 报错，请确认使用 XeLaTeX 与完整 TeX Live 环境。

源文件：docs/student-review-quick-start.tex
图片目录：docs/images/student-review/
文档不包含真实学生账号、密码或姓名。
