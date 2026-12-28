import os
import shutil
import zipfile

from docx import Document
from docx_generator import _set_cell_lines

APP_DIR = os.path.dirname(os.path.abspath(__file__))
RELEASE_ROOT = os.path.join(APP_DIR, "release")
RELEASE_NAME = "差旅报销助手-发布版"
RELEASE_DIR = os.path.join(RELEASE_ROOT, RELEASE_NAME)
RELEASE_ZIP = os.path.join(RELEASE_ROOT, f"{RELEASE_NAME}.zip")

# Pure-ASCII CRLF batch script so Windows cmd.exe never garbles characters
AUTO_SETUP_BAT = "\r\n".join(
    [
        "@echo off",
        "setlocal EnableDelayedExpansion",
        "chcp 65001 >nul",
        'cd /d "%~dp0"',
        "",
        "echo ========================================================",
        "echo   Travel Reimbursement Helper - Auto Setup & Launcher",
        "echo ========================================================",
        "echo.",
        "",
        'set "VENV_PY=%~dp0.venv\\Scripts\\python.exe"',
        'if exist "!VENV_PY!" (',
        '    "!VENV_PY!" -c "import flask, waitress, docx, pymupdf, PIL, rapidocr_onnxruntime, easyofd" >nul 2>&1',
        "    if !errorlevel! equ 0 goto :RUN_APP",
        ")",
        "",
        "echo [1/3] Checking Python environment...",
        'set "SYS_PY="',
        "py -3.11 --version >nul 2>&1 && set \"SYS_PY=py -3.11\"",
        'if not defined SYS_PY (py -3.12 --version >nul 2>&1 && set "SYS_PY=py -3.12")',
        'if not defined SYS_PY (py -3.10 --version >nul 2>&1 && set "SYS_PY=py -3.10")',
        'if not defined SYS_PY (python --version >nul 2>&1 && set "SYS_PY=python")',
        "",
        "if not defined SYS_PY (",
        "    echo Python 3.10-3.12 not found. Trying to install Python 3.11 via winget...",
        "    where winget >nul 2>&1",
        "    if !errorlevel! equ 0 (",
        "        winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements",
        "        echo.",
        "        echo Python 3.11 installed! Please CLOSE this window and double-click this script again.",
        "        pause",
        "        exit /b 0",
        "    ) else (",
        "        echo Please install Python 3.11 from https://www.python.org/downloads/windows/",
        "        echo IMPORTANT: Check 'Add Python to PATH' during installation, then re-run this script.",
        "        start https://www.python.org/downloads/windows/",
        "        pause",
        "        exit /b 1",
        "    )",
        ")",
        "",
        "echo Found Python: !SYS_PY!",
        "echo [2/3] Creating local virtual environment (.venv)...",
        'if not exist "!VENV_PY!" (',
        "    !SYS_PY! -m venv .venv",
        "    if !errorlevel! neq 0 (",
        "        echo Failed to create virtual environment.",
        "        pause",
        "        exit /b 1",
        "    )",
        ")",
        "",
        "echo [3/3] Installing dependencies from Tsinghua PyPI mirror (first run takes ~1-2 min)...",
        '"!VENV_PY!" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple',
        "if !errorlevel! neq 0 (",
        "    echo Mirror failed, retrying with default PyPI...",
        '    "!VENV_PY!" -m pip install -r requirements.txt',
        "    if !errorlevel! neq 0 (",
        "        echo Dependency installation failed. Please check your internet connection.",
        "        pause",
        "        exit /b 1",
        "    )",
        ")",
        "",
        ":RUN_APP",
        "echo.",
        "echo Starting Travel Reimbursement Helper...",
        '"!VENV_PY!" "%~dp0app.py"',
        "pause",
        "",
    ]
)

USER_GUIDE_TXT = """========================================
       差旅报销自动整理助手 - 使用说明
========================================

一、首次启动（全自动安装环境）
1. 将本压缩包完整解压到任意目录（例如 D:\\差旅报销助手）。
2. 双击「一键启动（首次自动安装环境）.bat」。
   - 首次运行会自动创建本地虚拟环境并从国内清华源安装所需依赖（约 1~2 分钟）；
   - 如果电脑未安装 Python，会自动调用系统 winget 安装 Python 3.11（装完后重新双击即可）；
   - 第二次起双击 1 秒即开，无需再安装，后续可完全离线使用。
3. 启动后会自动在浏览器打开 http://127.0.0.1:5188（保持黑框开启，不用时关闭黑框即可退出）。

二、导入个人常用信息（推荐首次做一次）
- 在网页中点击「📚 同步历史常用项」，选择你存放历史报销文件夹的总目录（如桌面上的「发票」文件夹）；
- 软件会自动学习你以前用过的姓名、学号、指导老师、常用地点、事由项目（简称/卡号/全称）和常用事由，写入本地 config.json，之后全部支持下拉直接选！

三、日常报销三步走
1. 准备好文件夹：把本次出差的所有发票 PDF、证明 PDF/图片、微信/支付宝支付截图直接丢进同一个文件夹即可（无需手动建「发票」「支付记录」子文件夹；如果你已经建好了子文件夹也同样完全兼容）。
2. 点「📂 选择文件夹」：软件会自动区分发票、证明和支付截图，自动提取所有金额/路线/日期，并用本地 OCR 自动把所有支付截图和证明一一绑定到对应发票（支持合并订单和共用证明）。
3. 核对事由、地点、天数和总金额，点击「✨ 一键生成报销 Word 与规范目录」：
   - 第 1 页：自动填好的《项目支出报销事由单》固定表格；
   - 后续页面：每张发票严格独占一页、每张证明严格独占一页、对应支付截图单独成页整齐并排；
   - 自动将文件归档整理到「发票」「支付记录」子文件夹，并按「姓名-学号-日期-地点-老师-总金额」规范命名 Word 与文件夹（可选同时生成 .zip）。
"""


def _scrub_template(src_docx: str, dst_docx: str):
    """Copy template and replace personal sample values with clean blank placeholders."""
    os.makedirs(os.path.dirname(dst_docx), exist_ok=True)
    doc = Document(src_docx)
    tbl = doc.tables[0]
    _set_cell_lines(tbl.cell(1, 2), [""])
    _set_cell_lines(tbl.cell(1, 3), ["经办人:(学号)", "工作指导教师/博士："])
    _set_cell_lines(
        tbl.cell(2, 1),
        [
            "时间： 地点/供应商:  ",
            "事由：",
            "报销金额：",
            "交通：0元",
            "住宿：0元",
            "交通补餐补：180*1 =180元",
            "合计报销：【180元】",
        ],
    )
    _set_cell_lines(tbl.cell(3, 1), ["到账说明：转账到本人个人账户"])
    doc.save(dst_docx)


def build():
    if os.path.exists(RELEASE_DIR):
        shutil.rmtree(RELEASE_DIR)
    os.makedirs(RELEASE_DIR, exist_ok=True)

    # 1. Copy core Python files & requirements
    for fn in ("app.py", "config_store.py", "pdf_parser.py", "docx_generator.py", "requirements.txt"):
        shutil.copy2(os.path.join(APP_DIR, fn), os.path.join(RELEASE_DIR, fn))

    # 2. Copy static frontend
    shutil.copytree(os.path.join(APP_DIR, "static"), os.path.join(RELEASE_DIR, "static"))

    # 3. Copy & scrub Word template (no personal info)
    _scrub_template(
        os.path.join(APP_DIR, "templates_doc", "travel_template.docx"),
        os.path.join(RELEASE_DIR, "templates_doc", "travel_template.docx"),
    )

    # 4. Write auto-setup launcher (ASCII + CRLF)
    bat_path = os.path.join(RELEASE_DIR, "一键启动（首次自动安装环境）.bat")
    with open(bat_path, "wb") as f:
        f.write(AUTO_SETUP_BAT.encode("ascii"))

    # 5. Write friendly guide (UTF-8 with BOM so Windows Notepad renders Chinese cleanly)
    guide_path = os.path.join(RELEASE_DIR, "使用说明.txt")
    with open(guide_path, "wb") as f:
        f.write(b"\xef\xbb\xbf" + USER_GUIDE_TXT.encode("utf-8"))

    # 6. Create zip archive
    if os.path.exists(RELEASE_ZIP):
        os.remove(RELEASE_ZIP)
    with zipfile.ZipFile(RELEASE_ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(RELEASE_DIR):
            for fn in files:
                abs_f = os.path.join(root, fn)
                rel_f = os.path.relpath(abs_f, RELEASE_ROOT)
                zf.write(abs_f, rel_f)

    size_kb = os.path.getsize(RELEASE_ZIP) / 1024.0
    print(f"Release folder: {RELEASE_DIR}")
    print(f"Release zip:    {RELEASE_ZIP} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    build()
