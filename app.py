import os
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime

from flask import Flask, Response, jsonify, request, send_from_directory

from config_store import load_config, remember_submission, save_config, scan_history_into_config
from docx_generator import generate_reimbursement_package
from pdf_parser import render_file_to_png_bytes, scan_folder

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/favicon.ico")
def favicon():
    return ("", 204)


@app.route("/api/config", methods=["GET"])
def api_get_config():
    return jsonify(load_config())


@app.route("/api/sync-history", methods=["POST"])
def api_sync_history():
    data = request.get_json(silent=True) or {}
    base_dir = (data.get("base_dir") or "").strip()
    cfg = load_config()
    updated = scan_history_into_config(base_dir=base_dir, cfg=cfg)
    return jsonify(updated)


@app.route("/api/config", methods=["POST"])
def api_save_config():
    data = request.get_json(force=True)
    cfg = load_config()
    cfg.update(data)
    save_config(cfg)
    return jsonify(cfg)


@app.route("/api/pick-folder", methods=["POST"])
def api_pick_folder():
    """Open native Windows folder picker dialog."""
    data = request.get_json(silent=True) or {}
    initial_dir = data.get("initial_dir") or load_config().get("default_base_dir") or os.path.expanduser("~")
    if not os.path.isdir(initial_dir):
        initial_dir = os.path.expanduser("~")

    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(initialdir=initial_dir, title="选择差旅报销文件夹（包含 发票 和 支付记录）")
        root.destroy()
        return jsonify({"folder_path": os.path.normpath(selected) if selected else ""})
    except Exception as e:
        return jsonify({"error": f"打开文件夹选择器失败: {e}"}), 500


@app.route("/api/create-blank-folder", methods=["POST"])
def api_create_blank_folder():
    data = request.get_json(silent=True) or {}
    cfg = load_config()
    base_dir = data.get("base_dir") or cfg.get("default_base_dir") or os.path.expanduser("~/Desktop")
    if not os.path.isdir(base_dir):
        os.makedirs(base_dir, exist_ok=True)

    today = datetime.now().strftime("%Y%m%d")
    folder_name = (data.get("folder_name") or f"新建报销-{today}").strip()
    target = os.path.join(base_dir, folder_name)
    suffix = 1
    while os.path.exists(target):
        target = os.path.join(base_dir, f"{folder_name}-{suffix}")
        suffix += 1

    os.makedirs(os.path.join(target, "发票"), exist_ok=True)
    os.makedirs(os.path.join(target, "支付记录"), exist_ok=True)

    try:
        os.startfile(target)
    except Exception:
        pass

    return jsonify({"folder_path": os.path.normpath(target)})


@app.route("/api/scan", methods=["POST"])
def api_scan():
    data = request.get_json(force=True)
    folder_path = (data.get("folder_path") or "").strip()
    if not folder_path:
        return jsonify({"error": "请先选择或输入报销文件夹路径"}), 400
    try:
        result = scan_folder(folder_path)
        return jsonify(result)
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        return jsonify({"error": f"扫描失败: {e}"}), 500


@app.route("/api/preview")
def api_preview():
    filepath = request.args.get("path", "")
    dpi = int(request.args.get("dpi", "110"))
    dpi = max(60, min(dpi, 220))
    if not filepath or not os.path.isfile(filepath):
        return jsonify({"error": "文件不存在"}), 404
    try:
        img_bytes, mime = render_file_to_png_bytes(filepath, page_index=0, dpi=dpi)
        return Response(img_bytes, mimetype=mime)
    except Exception as e:
        return jsonify({"error": f"预览生成失败: {e}"}), 500


@app.route("/api/generate", methods=["POST"])
def api_generate():
    payload = request.get_json(force=True)
    try:
        res = generate_reimbursement_package(payload)
        form = payload.get("form", {})
        remember_submission(
            name=form.get("name", ""),
            student_id=form.get("student_id", ""),
            teacher=form.get("teacher", ""),
            project_short=form.get("project_short", ""),
            project_card=form.get("project_card", ""),
            project_full=form.get("project_full", ""),
            location=form.get("location", ""),
            location_short=form.get("location_short", ""),
            reason=form.get("reason", ""),
            folder_path=res["final_folder"],
        )
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": f"生成失败: {e}"}), 500


@app.route("/api/open-path", methods=["POST"])
def api_open_path():
    data = request.get_json(force=True)
    target = os.path.normpath((data.get("path") or "").strip())
    if not target or not os.path.exists(target):
        return jsonify({"error": f"路径不存在: {target}"}), 404
    try:
        if os.path.isdir(target):
            subprocess.Popen(["explorer", target])
        else:
            os.startfile(target)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def main():
    port = int(os.environ.get("BAOXIAO_PORT", "5188"))
    url = f"http://127.0.0.1:{port}"
    # Ensure config.json is bootstrapped from historical folders on first start
    load_config()
    no_browser = "--no-browser" in sys.argv
    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"\n  差旅报销自动整理助手已启动: {url}")
    print("  关闭此窗口即可退出程序。\n")
    from waitress import serve
    serve(app, host="127.0.0.1", port=port, threads=6)


if __name__ == "__main__":
    main()
