#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在单独的 Python 进程中导出幻灯片 PNG（优先 Windows PowerPoint COM，无 COM 时自动回落 LibreOffice + pdftoppm）。"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import win32com.client as win32
except ImportError:
    win32 = None


def dispatch():
    if win32 is None:
        raise RuntimeError("渲染需要 Windows 桌面 PowerPoint 和 pywin32")
    return win32.DispatchEx("PowerPoint.Application")


def _export_libreoffice(pptx: Path, directory: Path, w: int, h: int, all_slides: bool) -> int:
    """跨平台兜底：LibreOffice 转 PDF + pdftoppm 转 PNG + PIL 精确缩放到 (w, h)。"""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    pdftoppm = shutil.which("pdftoppm")
    if not soffice or not pdftoppm:
        raise RuntimeError("无 Windows PowerPoint COM，且未找到 soffice / pdftoppm 兜底工具")
    from PIL import Image

    pptx = pptx.resolve()
    with tempfile.TemporaryDirectory(prefix="lo-render-", dir=directory,
                                     ignore_cleanup_errors=True) as work:
        work_dir = Path(work)
        copy = work_dir / "source.pptx"
        shutil.copyfile(pptx, copy)
        import math, os, signal
        lo_profile = (work_dir / "lo_profile").resolve()
        env = {**os.environ, "HOME": str(work_dir)}

        def _run_pg(cmd, timeout_s):
            kw = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True, "env": env}
            if os.name != "nt":
                kw["start_new_session"] = True
            proc = subprocess.Popen(cmd, **kw)
            try:
                out, err = proc.communicate(timeout=timeout_s)
                return proc.returncode, out, err
            except subprocess.TimeoutExpired:
                if os.name != "nt":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                proc.communicate()
                raise RuntimeError(f"命令超时（{timeout_s}s）并已清理进程树: {cmd[0]}")

        cmd_pdf = [soffice, "--headless", "--norestore", "--nofirststartwizard", "--nologo", "--nodefault",
                   f"-env:UserInstallation={lo_profile.as_uri()}",
                   "--convert-to", "pdf", "--outdir", str(work_dir), str(copy)]
        rc1, out1, err1 = _run_pg(cmd_pdf, 55)
        pdf = work_dir / "source.pdf"
        if rc1 != 0 or not pdf.is_file():
            raise RuntimeError(f"LibreOffice 转 PDF 失败: {(err1 or out1).strip()}")

        prefix = work_dir / "page"
        render_dpi = max(150, min(300, int(math.ceil(w / 13.3333))))
        cmd_png = [pdftoppm, "-png", "-r", str(render_dpi)]
        if not all_slides:
            cmd_png += ["-f", "1", "-l", "1"]
        cmd_png += [str(pdf), str(prefix)]
        rc2, out2, err2 = _run_pg(cmd_png, 30)
        if rc2 != 0:
            raise RuntimeError(f"pdftoppm 转 PNG 失败: {(err2 or out2).strip()}")

        pages = sorted(work_dir.glob("page-*.png"),
                       key=lambda p: int(p.stem.rsplit("-", 1)[-1]) if p.stem.rsplit("-", 1)[-1].isdigit() else 0)
        if not pages:
            raise RuntimeError("pdftoppm 未产出任何 PNG")
        for idx, src_png in enumerate(pages, 1):
            target = directory / f"slide_{idx:03d}.png"
            with Image.open(src_png) as im:
                if im.size != (w, h):
                    src_ar = im.width / max(1, im.height)
                    dst_ar = w / max(1, h)
                    if abs(src_ar - dst_ar) / max(dst_ar, 1e-6) > 0.02:
                        raise RuntimeError(f"导出宽高比 {im.size} ({src_ar:.3f}) 与目标 {(w, h)} ({dst_ar:.3f}) 不一致，拒绝拉伸")
                    im = im.convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
                im.save(target, "PNG")
        return len(pages)


def _export(pptx: Path, directory: Path, w: int, h: int, all_slides: bool) -> int:
    """复制源文件，防止 COM 返回同一路径下已经打开的旧版本；无 COM 时走 LibreOffice。"""
    try:
        app = dispatch()
    except RuntimeError:
        if win32 is None:
            return _export_libreoffice(pptx, directory, w, h, all_slides)
        raise
    pptx = pptx.resolve()
    with tempfile.TemporaryDirectory(prefix="source-", dir=directory,
                                     ignore_cleanup_errors=True) as work:
        copy = Path(work) / "source.pptx"
        shutil.copyfile(pptx, copy)
        pres = app.Presentations.Open(str(copy), ReadOnly=True, WithWindow=False)
        try:
            count = pres.Slides.Count if all_slides else 1
            for index in range(1, count + 1):
                target = directory / f"slide_{index:03d}.png"
                pres.Slides(index).Export(str(target), "PNG", w, h)
                if not target.is_file() or not target.stat().st_size:
                    raise RuntimeError(f"PowerPoint 没有导出第 {index} 页 PNG")
        finally:
            pres.Close()
    return count


def do_render(pptx: str, png: str, w: int, h: int) -> str:
    out = Path(png).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="render-", dir=out.parent,
                                     ignore_cleanup_errors=True) as work:
        directory = Path(work)
        _export(Path(pptx), directory, w, h, all_slides=False)
        (directory / "slide_001.png").replace(out)
    digest = hashlib.md5(out.read_bytes()).hexdigest()[:12]
    return f"OK\t{time.perf_counter() - start:.3f}\t{digest}"


def do_renderall(pptx: str, outdir: str, w: int, h: int) -> str:
    out = Path(outdir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="render-", dir=out,
                                     ignore_cleanup_errors=True) as work:
        directory = Path(work)
        count = _export(Path(pptx), directory, w, h, all_slides=True)
        for picture in directory.glob("slide_*.png"):
            picture.replace(out / picture.name)
    return f"OK\t{time.perf_counter() - start:.3f}\t{count}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("render", "导出第 1 页 PNG"), ("renderall", "导出全部幻灯片")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("pptx")
        command.add_argument("output")
        command.add_argument("width", type=int)
        command.add_argument("height", type=int)
    args = parser.parse_args()
    try:
        if args.command == "renderall":
            result = do_renderall(args.pptx, args.output, args.width, args.height)
        else:
            result = do_render(args.pptx, args.output, args.width, args.height)
    except Exception as exc:
        print(f"ERR {exc}", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
