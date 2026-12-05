"""Nivo V2.1 离线中文 OCR 核心引擎与财务票据二维空间版面抽取器（Spatial KIE）。

本模块深度研读并借鉴 PaddlePaddle/PaddleOCR（Apache-2.0 许可，详见
`docs/licenses/Apache-2.0-PaddleOCR.txt`）的工业级文档 OCR 架构与经典后处理算法：
1. 离线推理后端：优先采用基于官方 Apache-2.0 PP-OCRv4 模型（`ch_PP-OCRv4_det` +
   `ch_ppocr_mobile_v2.0_cls` + `ch_PP-OCRv4_rec`）的 `rapidocr-onnxruntime`（ONNX Runtime
   纯 CPU 轻量推理，约 15.4 MB 模型体积，零外部 API Key、零 GPU 依赖、低内存占用），
   并支持通过环境变量 `NIVO_OCR_BACKEND=paddleocr` 可选切换至官方 `paddleocr`。
2. 改编自 PaddleOCR 的核心算法（保留 Apache-2.0 开源合规标注）：
   - `sorted_boxes` 二维阅读顺序排序（源自 `PaddleOCR/tools/infer/predict_system.py`），
     并升级为按文本行高自适应聚类的视觉行还原；
   - 大图安全限幅缩放预处理（源自 `PaddleOCR/tools/infer/utility.py` `resize_img`），
     叠加 EXIF 自动旋转与低对比度温和增强，防止高分辨率拍照图引发内存峰值；
   - 0°/90°/180°/270° 文档方向自动探测与纠偏（思路源自 `PaddleOCR/paddleocr/_pipelines/doc_preprocessor.py`）；
   - 中国增值税/数电票二维空间键值抽取器（Spatial KIE，融合同排右邻、紧邻下方与购销分区坐标推理），
     精准提取全部核心字段并输出字段级置信度与会计勾稽预警；
   - 无文字层扫描版 PDF 自动光栅化/提图送检（优先 `pymupdf` 渲染，其次 `pypdfium2` / `pypdf` 提图）；
   - 银行回单与差旅报销小票专用解析器（`parse_receipt_bytes`），自动生成平衡借贷凭证草稿建议。

Copyright Notice for Adapted Post-Processing Algorithms:
    Portions of `sorted_boxes` and safe image resize logic are adapted from
    PaddlePaddle/PaddleOCR (Copyright (c) 2020-2025 PaddlePaddle Authors),
    licensed under the Apache License, Version 2.0.
"""
from __future__ import annotations

import gc
import io
import logging
import math
import os
import re
import statistics
import threading
import time
from datetime import date
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── 安全与性能边界常量 ──
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_MAX_IMAGE_SIDE = 1600
_MAX_PDF_OCR_PAGES = 3
_PDF_RENDER_DPI = 180
_DEFAULT_LOW_CONF_THRESH = 0.80

# 财务票据方向探测中文锚点关键词（区分顶部抬头与底部汇总，精准判定 0° 正向 vs 180° 倒置）
_FINANCE_HEADER_KEYWORDS = ("电子发票", "增值税", "发票号码", "开票日期", "电子回单", "银行电子回单", "中国工商银行", "中国建设银行", "招商银行", "中国农业银行", "中国银行")
_FINANCE_FOOTER_KEYWORDS = ("价税合计", "合计", "备注", "开票人", "小写", "用途", "附言", "入账成功")
_FINANCE_ANCHOR_KEYWORDS = (
    "发票", "电子发票", "增值税", "号码", "开票日期", "购买方", "销售方",
    "纳税人", "价税合计", "金额", "税额", "合计", "回单", "银行",
    "付款", "收款", "转账", "流水", "交易", "摘要", "报销", "行程", "车票", "实付",
)

# 进程级线程安全懒加载单例状态（严禁在 import 或 app.py 启动时提前加载占内存）
_ENGINE_LOCK = threading.RLock()
_OCR_INSTANCE: Any = None
_OCR_BACKEND_NAME: str = ""
_OCR_INIT_ERROR: str = ""


def shrink_pymupdf_store() -> None:
    """立即收缩 PyMuPDF（MuPDF 默认 256MB C 级）全局渲染对象缓存，避免低内存云主机持续累积常驻内存。"""
    try:
        import pymupdf

        pymupdf.TOOLS.store_shrink(100)
    except Exception:
        pass


def _resolve_model_cache_dir() -> str:
    """解析可选的自定义离线模型缓存目录（默认使用项目 `.ocr-models` 并受 `.gitignore` 忽略）。"""
    env_dir = (os.getenv("NIVO_OCR_MODEL_DIR") or "").strip()
    if env_dir:
        return env_dir
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(project_root, ".ocr-models")


def _load_ocr_engine() -> tuple[Any, str]:
    """线程安全懒加载本地离线 PaddleOCR / PP-OCR ONNX 推理实例。"""
    global _OCR_INSTANCE, _OCR_BACKEND_NAME, _OCR_INIT_ERROR
    if _OCR_INSTANCE is not None:
        return _OCR_INSTANCE, _OCR_BACKEND_NAME

    with _ENGINE_LOCK:
        if _OCR_INSTANCE is not None:
            return _OCR_INSTANCE, _OCR_BACKEND_NAME

        preferred = (os.getenv("NIVO_OCR_BACKEND") or "auto").strip().lower()
        if preferred in ("disabled", "none", "off"):
            _OCR_INIT_ERROR = "离线 OCR 已通过环境变量禁用"
            return None, ""

        backend_order = (
            ("paddleocr", "rapidocr")
            if preferred == "paddleocr"
            else ("rapidocr", "paddleocr")
        )
        errors: list[str] = []

        for candidate in backend_order:
            if candidate == "rapidocr":
                try:
                    from rapidocr_onnxruntime import RapidOCR

                    # 显式启用文字行方向分类（0°/180°）并按 CPU 核心数合理配置 ONNX 线程数提升推理吞吐
                    default_threads = max(2, min(6, (os.cpu_count() or 4)))
                    cpu_threads = max(1, min(8, int(os.getenv("NIVO_OCR_THREADS", str(default_threads)) or default_threads)))
                    inst = RapidOCR(
                        intra_op_num_threads=cpu_threads,
                        inter_op_num_threads=1,
                        use_angle_cls=True,
                    )
                    _OCR_INSTANCE = inst
                    _OCR_BACKEND_NAME = "PaddleOCR (PP-OCRv4 ONNX)"
                    _OCR_INIT_ERROR = ""
                    logger.info("离线中文 OCR 引擎懒加载成功: %s", _OCR_BACKEND_NAME)
                    return _OCR_INSTANCE, _OCR_BACKEND_NAME
                except Exception as exc:
                    errors.append(f"rapidocr_onnxruntime: {exc}")

            elif candidate == "paddleocr":
                try:
                    from paddleocr import PaddleOCR

                    cache_dir = _resolve_model_cache_dir()
                    os.makedirs(cache_dir, exist_ok=True)
                    inst = PaddleOCR(
                        lang="ch",
                        use_textline_orientation=True,
                        use_doc_orientation_classify=False,
                    )
                    _OCR_INSTANCE = inst
                    _OCR_BACKEND_NAME = "PaddleOCR (Native)"
                    _OCR_INIT_ERROR = ""
                    logger.info("离线中文 OCR 引擎懒加载成功: %s", _OCR_BACKEND_NAME)
                    return _OCR_INSTANCE, _OCR_BACKEND_NAME
                except Exception as exc:
                    errors.append(f"paddleocr: {exc}")

        _OCR_INIT_ERROR = "; ".join(errors) or "未安装可用的离线 OCR 推理后端"
        logger.warning("离线中文 OCR 引擎不可用: %s", _OCR_INIT_ERROR)
        return None, ""


def is_ocr_available() -> bool:
    """检查当前运行环境是否具备可用的本地离线中文 OCR 能力（不提前加载模型权重）。"""
    preferred = (os.getenv("NIVO_OCR_BACKEND") or "auto").strip().lower()
    if preferred in ("disabled", "none", "off"):
        return False
    if _OCR_INSTANCE is not None:
        return True
    import importlib.util

    return bool(
        importlib.util.find_spec("rapidocr_onnxruntime")
        or importlib.util.find_spec("paddleocr")
    )


def get_ocr_backend_info() -> dict:
    """返回当前离线 OCR 后端状态、已加载引擎名称与模型缓存目录元数据。"""
    return {
        "available": is_ocr_available(),
        "loaded": _OCR_INSTANCE is not None,
        "engine_name": _OCR_BACKEND_NAME or ("PaddleOCR (PP-OCRv4 ONNX)" if is_ocr_available() else ""),
        "init_error": _OCR_INIT_ERROR,
        "model_cache_dir": _resolve_model_cache_dir(),
    }


def _preprocess_pil_image(img, max_side: int = _MAX_IMAGE_SIDE):
    """对输入 PIL 图像执行 EXIF 纠偏、安全限幅防 OOM 与温和对比度增强。

    图像长边限幅策略改编自 PaddleOCR `tools/infer/utility.py` 的 `resize_img` 思路（Apache-2.0）。
    """
    from PIL import Image, ImageOps, ImageStat

    # 1) 按手机拍照 EXIF Orientation 自动扶正
    processed = ImageOps.exif_transpose(img)
    if processed.mode != "RGB":
        processed = processed.convert("RGB")

    # 2) 大图安全限幅（防止 4K/12MP 手机照片引发内存与 CPU 峰值）
    w, h = processed.size
    longest = max(w, h)
    if longest > max_side and longest > 0:
        scale = float(max_side) / float(longest)
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        processed = processed.resize(new_size, Image.Resampling.LANCZOS)

    # 3) 仅在低对比度/暗光拍照场景下施加温和自动对比度增强（保留白底高清票据锐度）
    gray = processed.convert("L")
    stat = ImageStat.Stat(gray)
    stddev = float(stat.stddev[0]) if stat.stddev else 50.0
    if stddev < 32.0:
        processed = ImageOps.autocontrast(processed, cutoff=0.5)
    gray.close()
    return processed


def _normalize_box_points(raw_box: Any) -> list[list[float]]:
    """将不同 OCR 后端返回的四点坐标统一规范为 `[[x1,y1],[x2,y2],[x3,y3],[x4,y4]]`。"""
    pts: list[list[float]] = []
    try:
        for p in raw_box:
            pts.append([round(float(p[0]), 2), round(float(p[1]), 2)])
    except Exception:
        return [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]]
    while len(pts) < 4:
        pts.append(pts[-1] if pts else [0.0, 0.0])
    return pts[:4]


def _make_line_item(raw_box: Any, text: str, score: float) -> dict:
    """将单条 OCR 检测识别结果封装为带完整二维包围盒几何特征的字典。"""
    box = _normalize_box_points(raw_box)
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    w = max(1.0, x_max - x_min)
    h = max(1.0, y_max - y_min)
    return {
        "box": box,
        "text": str(text or "").strip(),
        "score": round(float(score or 0.0), 4),
        "x_min": round(x_min, 2),
        "y_min": round(y_min, 2),
        "x_max": round(x_max, 2),
        "y_max": round(y_max, 2),
        "cx": round((x_min + x_max) / 2.0, 2),
        "cy": round((y_min + y_max) / 2.0, 2),
        "w": round(w, 2),
        "h": round(h, 2),
    }


def sorted_boxes(lines: list[dict], y_tolerance: Optional[float] = None) -> list[dict]:
    """按二维视觉阅读顺序（从上到下、同行从左到右）排序 OCR 文本框。

    本函数改编自 PaddlePaddle/PaddleOCR `tools/infer/predict_system.py` 的经典
    `sorted_boxes` 算法（Apache-2.0 许可），并将固定 `10px` 容差升级为结合文本行高
    中位数的自适应容差，以兼容不同分辨率的手机拍照图与 200 DPI 扫描 PDF。
    """
    if len(lines) <= 1:
        return list(lines)

    if y_tolerance is None:
        heights = [float(item.get("h") or 0.0) for item in lines if float(item.get("h") or 0.0) > 1.0]
        med_h = statistics.median(heights) if heights else 18.0
        y_tolerance = max(10.0, med_h * 0.55)

    ordered = sorted(lines, key=lambda item: (item["box"][0][1], item["box"][0][0]))
    num_boxes = len(ordered)
    for i in range(num_boxes - 1):
        for j in range(i, -1, -1):
            if (
                abs(ordered[j + 1]["box"][0][1] - ordered[j]["box"][0][1]) < y_tolerance
                and ordered[j + 1]["box"][0][0] < ordered[j]["box"][0][0]
            ):
                ordered[j], ordered[j + 1] = ordered[j + 1], ordered[j]
            else:
                break
    return ordered


def group_lines_into_visual_rows(lines: list[dict], y_tolerance: Optional[float] = None) -> list[list[dict]]:
    """基于行中心纵坐标自适应聚排，将排序后的 OCR 文本框归并为自然视觉行列表。"""
    if not lines:
        return []
    ordered = sorted_boxes(lines, y_tolerance=y_tolerance)
    heights = [float(item.get("h") or 0.0) for item in ordered if float(item.get("h") or 0.0) > 1.0]
    med_h = statistics.median(heights) if heights else 18.0
    row_tol = y_tolerance if y_tolerance is not None else max(10.0, med_h * 0.58)

    rows: list[list[dict]] = []
    row_cys: list[float] = []
    for item in ordered:
        if not item.get("text"):
            continue
        cy = float(item["cy"])
        placed = False
        # 优先与最后 2 个视觉行比较中心 Y，处理轻微倾斜票据跨行抖动
        for r_idx in range(len(rows) - 1, max(-1, len(rows) - 3), -1):
            if abs(cy - row_cys[r_idx]) <= row_tol:
                rows[r_idx].append(item)
                row_cys[r_idx] = sum(x["cy"] for x in rows[r_idx]) / len(rows[r_idx])
                placed = True
                break
        if not placed:
            rows.append([item])
            row_cys.append(cy)

    # 每行内部严格按 x_min 升序排列，整体按行中心 Y 升序排列
    paired = sorted(zip(row_cys, rows), key=lambda pair: pair[0])
    return [sorted(r, key=lambda x: x["x_min"]) for _, r in paired]


def _run_raw_inference(engine: Any, backend_name: str, rgb_array) -> list[dict]:
    """在指定离线 OCR 后端上执行一次单图推理并返回标准化文本框列表。"""
    items: list[dict] = []
    if backend_name.startswith("PaddleOCR (PP-OCRv4 ONNX)"):
        # RapidOCR 期望 BGR 或 RGB numpy 数组，此处统一传 RGB->BGR 保持与 OpenCV 训练分布一致
        bgr_array = rgb_array[:, :, ::-1]
        result, _ = engine(bgr_array)
        if result:
            for row in result:
                if len(row) >= 3:
                    box, txt, score = row[0], row[1], row[2]
                    txt_clean = str(txt or "").strip()
                    if txt_clean:
                        items.append(_make_line_item(box, txt_clean, float(score or 0.0)))
        del bgr_array
    else:
        # 兼容 PaddleOCR 3.x (`predict`) 与 2.x (`ocr`) 接口
        if hasattr(engine, "predict"):
            res_list = engine.predict(rgb_array)
            for page_res in (res_list or []):
                polys = page_res.get("rec_polys") or page_res.get("dt_polys") or []
                texts = page_res.get("rec_texts") or []
                scores = page_res.get("rec_scores") or []
                for box, txt, score in zip(polys, texts, scores):
                    txt_clean = str(txt or "").strip()
                    if txt_clean:
                        items.append(_make_line_item(box, txt_clean, float(score or 0.0)))
        elif hasattr(engine, "ocr"):
            res_list = engine.ocr(rgb_array, cls=True)
            for page_res in (res_list or []):
                for row in (page_res or []):
                    if len(row) >= 2 and isinstance(row[1], (list, tuple)) and len(row[1]) >= 2:
                        box, (txt, score) = row[0], row[1]
                        txt_clean = str(txt or "").strip()
                        if txt_clean:
                            items.append(_make_line_item(box, txt_clean, float(score or 0.0)))
    return items


def _score_orientation_candidate(lines: list[dict], img_height: float = 0.0) -> dict:
    """综合财务中文关键词命中数、水平框占比、页头/页尾上下几何正向性与识别置信度评估方向质量。"""
    if not lines:
        return {
            "quality": 0.0,
            "avg_confidence": 0.0,
            "keyword_hits": 0,
            "vertical_ratio": 1.0,
            "upside_down": False,
        }
    avg_conf = sum(it["score"] for it in lines) / len(lines)
    joined = "".join(it["text"] for it in lines)
    kw_hits = sum(1 for kw in _FINANCE_ANCHOR_KEYWORDS if kw in joined)
    vert_cnt = sum(1 for it in lines if it["h"] > it["w"] * 1.15 and len(it["text"]) >= 2)
    vert_ratio = vert_cnt / max(1, len(lines))
    horiz_ratio = 1.0 - vert_ratio
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", joined))

    # 页级上下几何正向性判别（解决文字行分类器把 180° 倒置整页每行都读正、导致抬头在底部的陷阱）
    h_ref = float(img_height) if img_height > 10.0 else max((it["y_max"] for it in lines), default=1000.0)
    hdr_ys = [it["cy"] / h_ref for it in lines if any(k in it["text"] for k in _FINANCE_HEADER_KEYWORDS)]
    ftr_ys = [it["cy"] / h_ref for it in lines if any(k in it["text"] for k in _FINANCE_FOOTER_KEYWORDS)]
    upright_bonus = 0.0
    upside_down = False
    if hdr_ys and ftr_ys:
        avg_hdr_y = sum(hdr_ys) / len(hdr_ys)
        avg_ftr_y = sum(ftr_ys) / len(ftr_ys)
        if avg_hdr_y < avg_ftr_y - 0.12:
            upright_bonus = 45.0
        elif avg_hdr_y > avg_ftr_y + 0.12:
            upright_bonus = -90.0
            upside_down = True
    elif hdr_ys:
        avg_hdr_y = sum(hdr_ys) / len(hdr_ys)
        if avg_hdr_y < 0.42:
            upright_bonus = 25.0
        elif avg_hdr_y > 0.62:
            upright_bonus = -70.0
            upside_down = True
    elif ftr_ys:
        avg_ftr_y = sum(ftr_ys) / len(ftr_ys)
        if avg_ftr_y > 0.52:
            upright_bonus = 20.0
        elif avg_ftr_y < 0.35:
            upright_bonus = -60.0
            upside_down = True

    quality = (
        kw_hits * 22.0
        + avg_conf * 45.0
        + horiz_ratio * 20.0
        + min(zh_chars, 60) * 0.4
        + min(len(lines), 25) * 0.5
        + upright_bonus
    )
    return {
        "quality": round(quality, 3),
        "avg_confidence": round(avg_conf, 4),
        "keyword_hits": kw_hits,
        "vertical_ratio": round(vert_ratio, 4),
        "upside_down": upside_down,
    }


def _rotate_pil_cw(pil_img, cw_degrees: int):
    """按顺时针角度（0/90/180/270）无损旋转 PIL 图像。"""
    from PIL import Image

    deg = int(cw_degrees) % 360
    if deg == 90:
        return pil_img.transpose(Image.Transpose.ROTATE_270)
    if deg == 180:
        return pil_img.transpose(Image.Transpose.ROTATE_180)
    if deg == 270:
        return pil_img.transpose(Image.Transpose.ROTATE_90)
    return pil_img


def run_ocr_on_pil_image(pil_img, *, auto_rotate: bool = True) -> dict:
    """对单张 PIL 图像执行线程安全的离线 PaddleOCR 推理（含方向自动纠偏与行聚排）。"""
    import numpy as np

    t0 = time.perf_counter()
    engine, backend_name = _load_ocr_engine()
    if engine is None:
        return {
            "available": False,
            "engine_name": "",
            "lines": [],
            "visual_rows": [],
            "full_text": "",
            "avg_confidence": 0.0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "rotated_angle": 0,
            "image_width": int(pil_img.size[0]),
            "image_height": int(pil_img.size[1]),
            "error": _OCR_INIT_ERROR or "离线 OCR 引擎未就绪",
        }

    prepped = _preprocess_pil_image(pil_img)
    try:
        arr0 = np.asarray(prepped, dtype=np.uint8)
        with _ENGINE_LOCK:
            lines0 = _run_raw_inference(engine, backend_name, arr0)
        del arr0

        best_angle = 0
        best_lines = lines0
        best_w, best_h = prepped.size
        best_metrics = _score_orientation_candidate(lines0, img_height=best_h)

        # 若正向结果置信度高、水平文本占比高、非倒置且命中核心财务关键词，直接跳过旋转试探（极致省时）
        need_probe = auto_rotate and (
            not lines0
            or best_metrics["upside_down"]
            or best_metrics["vertical_ratio"] >= 0.30
            or best_metrics["avg_confidence"] < 0.80
            or best_metrics["keyword_hits"] < 2
        )
        if need_probe:
            # 若 0° 明确判定为 180° 倒置，直接优先试 180°；否则先试 90°/270° 侧转再试 180°
            probe_order = (180, 90, 270) if best_metrics["upside_down"] else (90, 270, 180)
            for cand_deg in probe_order:
                rot_img = _rotate_pil_cw(prepped, cand_deg)
                try:
                    rot_arr = np.asarray(rot_img, dtype=np.uint8)
                    with _ENGINE_LOCK:
                        cand_lines = _run_raw_inference(engine, backend_name, rot_arr)
                    del rot_arr
                    cand_metrics = _score_orientation_candidate(cand_lines, img_height=rot_img.size[1])
                    if cand_metrics["quality"] > best_metrics["quality"] + 2.0:
                        best_angle = cand_deg
                        best_lines = cand_lines
                        best_metrics = cand_metrics
                        best_w, best_h = rot_img.size
                    # 仅当达到正向（非倒置）+ 高置信 + 水平文本条件时提前终止试探
                    if (
                        not cand_metrics["upside_down"]
                        and best_metrics["keyword_hits"] >= 3
                        and best_metrics["avg_confidence"] >= 0.88
                        and best_metrics["vertical_ratio"] < 0.22
                    ):
                        break
                finally:
                    rot_img.close()
    finally:
        prepped.close()

    ordered_lines = sorted_boxes(best_lines)
    visual_rows = group_lines_into_visual_rows(ordered_lines)
    full_text = "\n".join(
        " ".join(tok["text"] for tok in row)
        for row in visual_rows
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "available": True,
        "engine_name": backend_name,
        "lines": ordered_lines,
        "visual_rows": visual_rows,
        "full_text": full_text,
        "avg_confidence": best_metrics["avg_confidence"],
        "elapsed_ms": elapsed_ms,
        "rotated_angle": best_angle,
        "image_width": int(best_w),
        "image_height": int(best_h),
    }


def run_ocr_on_image_bytes(
    content: bytes,
    *,
    auto_rotate: bool = True,
    actor: Optional[dict] = None,
    ledger_id: Optional[int] = None,
) -> dict:
    """对原始图片字节流（JPG/PNG/WEBP/BMP）执行离线 PaddleOCR 推理并及时释放图像缓冲（传入 `actor` 时扣减月度 OCR 额度）。"""
    if not content:
        raise ValueError("待识别图片内容为空")
    if len(content) > _MAX_IMAGE_BYTES:
        raise ValueError("待识别图片大小超过 20 MB 安全上限")
    if actor is not None:
        from app.services.entitlement_service import EntitlementService
        EntitlementService.consume_ocr_quota(actor, ledger_id=ledger_id)

    from PIL import Image

    try:
        with Image.open(io.BytesIO(content)) as img:
            result = run_ocr_on_pil_image(img, auto_rotate=auto_rotate)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("无法打开图片文件，请确认上传有效的 JPG/PNG/WEBP/BMP 图片") from exc
    return result


def run_ocr_on_pdf_bytes(
    content: bytes,
    *,
    max_pages: int = _MAX_PDF_OCR_PAGES,
    dpi: int = _PDF_RENDER_DPI,
    actor: Optional[dict] = None,
    ledger_id: Optional[int] = None,
) -> dict:
    """对无文字层扫描版 PDF 自动光栅化渲染或提图并送入离线 PaddleOCR 推理（传入 `actor` 时扣减月度 OCR 额度）。

    渲染优先级：
    1. `pymupdf`（fitz）高精度 200 DPI 页面光栅化（同时覆盖纯扫描图与矢量转曲 PDF）；
    2. `pypdfium2` 页面渲染（可选）；
    3. `pypdf` 内嵌图片提取（零额外渲染依赖兜底）。
    """
    t0 = time.perf_counter()
    if not content or not content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-"):
        raise ValueError("上传文件不是有效的 PDF 格式")
    if actor is not None:
        from app.services.entitlement_service import EntitlementService
        EntitlementService.consume_ocr_quota(actor, ledger_id=ledger_id)

    from PIL import Image

    page_images: list[Any] = []
    render_source = ""

    # 1) 优先使用 PyMuPDF（fitz）高精度光栅化渲染
    try:
        import pymupdf

        with pymupdf.open(stream=content, filetype="pdf") as doc:
            page_limit = min(len(doc), max(1, int(max_pages)))
            zoom = float(dpi) / 72.0
            mat = pymupdf.Matrix(zoom, zoom)
            for idx in range(page_limit):
                pix = doc[idx].get_pixmap(matrix=mat, alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                page_images.append(img)
                del pix
        if page_images:
            render_source = "pymupdf"
    except Exception as exc:
        logger.debug("PyMuPDF 渲染 PDF 回退: %s", exc)
    finally:
        shrink_pymupdf_store()

    # 2) 次选 pypdfium2
    if not page_images:
        try:
            import pypdfium2 as pdfium

            pdf_doc = pdfium.PdfDocument(content)
            try:
                page_limit = min(len(pdf_doc), max(1, int(max_pages)))
                scale = float(dpi) / 72.0
                for idx in range(page_limit):
                    bitmap = pdf_doc[idx].render(scale=scale)
                    page_images.append(bitmap.to_pil().convert("RGB"))
            finally:
                pdf_doc.close()
            if page_images:
                render_source = "pypdfium2"
        except Exception as exc:
            logger.debug("pypdfium2 渲染 PDF 回退: %s", exc)

    # 3) 兜底使用 pypdf 提取 PDF 内嵌扫描位图
    if not page_images:
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            for page in reader.pages[: max(1, int(max_pages))]:
                for img_obj in getattr(page, "images", []):
                    img_data = getattr(img_obj, "data", None)
                    if img_data:
                        with Image.open(io.BytesIO(img_data)) as raw_im:
                            page_images.append(raw_im.convert("RGB"))
            if page_images:
                render_source = "pypdf_images"
        except Exception as exc:
            logger.debug("pypdf 提图回退失败: %s", exc)

    if not page_images:
        return {
            "available": is_ocr_available(),
            "engine_name": get_ocr_backend_info().get("engine_name", ""),
            "lines": [],
            "visual_rows": [],
            "full_text": "",
            "avg_confidence": 0.0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "rotated_angle": 0,
            "image_width": 0,
            "image_height": 0,
            "pages_processed": 0,
            "render_source": render_source,
        }

    all_lines: list[dict] = []
    all_rows: list[list[dict]] = []
    text_parts: list[str] = []
    engine_name = ""
    available = False
    first_w, first_h = 0, 0
    first_angle = 0
    y_offset = 0.0

    try:
        for p_idx, p_img in enumerate(page_images):
            res = run_ocr_on_pil_image(p_img, auto_rotate=True)
            available = available or bool(res.get("available"))
            if res.get("engine_name"):
                engine_name = res["engine_name"]
            if p_idx == 0:
                first_w = int(res.get("image_width") or 0)
                first_h = int(res.get("image_height") or 0)
                first_angle = int(res.get("rotated_angle") or 0)

            for item in res.get("lines") or []:
                shifted = dict(item)
                shifted["box"] = [[pt[0], round(pt[1] + y_offset, 2)] for pt in item["box"]]
                shifted["y_min"] = round(item["y_min"] + y_offset, 2)
                shifted["y_max"] = round(item["y_max"] + y_offset, 2)
                shifted["cy"] = round(item["cy"] + y_offset, 2)
                all_lines.append(shifted)
            if res.get("visual_rows"):
                all_rows.extend(res["visual_rows"])
            if res.get("full_text"):
                text_parts.append(res["full_text"])
            y_offset += float(res.get("image_height") or 1200) + 40.0
    finally:
        for p_img in page_images:
            try:
                p_img.close()
            except Exception:
                pass
        page_images.clear()
        gc.collect()

    avg_conf = (
        round(sum(it["score"] for it in all_lines) / len(all_lines), 4)
        if all_lines
        else 0.0
    )
    return {
        "available": available,
        "engine_name": engine_name,
        "lines": all_lines,
        "visual_rows": all_rows,
        "full_text": "\n".join(text_parts),
        "avg_confidence": avg_conf,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "rotated_angle": first_angle,
        "image_width": first_w,
        "image_height": int(y_offset) if len(text_parts) > 1 else first_h,
        "pages_processed": len(text_parts),
        "render_source": render_source,
    }


# ═════════════════════════════════════════════════════════════════════════════
#  中国财务票据 2D 空间键值版面抽取器（Spatial KIE）
# ═════════════════════════════════════════════════════════════════════════════

def _money_to_float(raw: Any) -> float:
    """将含千分位、币符或 OCR 近似符号的金额文本稳健转换为两位小数浮点数。"""
    if raw is None or isinstance(raw, bool):
        return 0.0
    if isinstance(raw, (int, float)):
        return round(float(raw), 2) if math.isfinite(float(raw)) else 0.0
    cleaned = str(raw).strip()
    cleaned = re.sub(r"[¥￥元,\s，]", "", cleaned)
    # 修复 OCR 常见小数点误识（如全角点或中文句号）
    cleaned = cleaned.replace("。", ".").replace("．", ".")
    m = re.search(r"-?\d+(?:\.\d{1,2})?", cleaned)
    if not m:
        return 0.0
    try:
        val = float(m.group(0))
        return round(val, 2) if math.isfinite(val) else 0.0
    except ValueError:
        return 0.0


def _normalize_cn_date(raw: str) -> str:
    """将中文年月日、紧凑 8 位数字或斜杠日期规范化为 YYYY-MM-DD。"""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    m = re.search(r"(20\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})", txt)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m8 = re.search(r"(20\d{2})(\d{2})(\d{2})", txt)
    if m8:
        y, mo, d = int(m8.group(1)), int(m8.group(2)), int(m8.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _clean_entity_name(raw: str) -> str:
    """清洗发票购销方或往来户名尾部的冗余标签残片与噪声标点。"""
    val = str(raw or "").strip()
    val = re.sub(
        r"\s*(?:统一社会信用代码|纳税人识别号|识别号|税号|开户行|地址|电话|账号|销售方|购买方|买方|卖方).*$",
        "",
        val,
    ).strip(" :：;；|｜,，")
    return val[:80]


def _find_spatial_value_near_label(
    lines: list[dict],
    label_pattern: str,
    *,
    value_regex: Optional[str] = None,
    x_bounds: Optional[tuple[float, float]] = None,
    y_bounds: Optional[tuple[float, float]] = None,
    allow_below: bool = True,
) -> tuple[str, float]:
    """基于 2D 坐标查找标签同行右侧或紧邻下方的字段值及其精确 OCR 置信度。"""
    pat = re.compile(label_pattern)
    candidates: list[tuple[float, str, float]] = []

    scoped = [
        it for it in lines
        if (x_bounds is None or (x_bounds[0] <= it["cx"] <= x_bounds[1]))
        and (y_bounds is None or (y_bounds[0] <= it["cy"] <= y_bounds[1]))
    ]

    for lbl in scoped:
        txt = lbl["text"]
        m = pat.search(txt)
        if not m:
            continue
        # 1) 同框内冒号后已有值（如「发票号码：26312000000123456789」）
        tail = txt[m.end():].strip(" :：|｜")
        if tail:
            if value_regex:
                vm = re.search(value_regex, tail)
                if vm:
                    val = vm.group(1) if vm.lastindex else vm.group(0)
                    candidates.append((100.0 + lbl["score"], val.strip(), float(lbl["score"])))
                    continue
            else:
                candidates.append((100.0 + lbl["score"], tail, float(lbl["score"])))
                continue

        # 2) 同行右侧最近邻文本框
        row_tol = max(14.0, lbl["h"] * 0.85)
        right_neighbors = [
            nb for nb in scoped
            if nb is not lbl
            and abs(nb["cy"] - lbl["cy"]) <= row_tol
            and nb["x_min"] >= lbl["x_min"] + 4.0
        ]
        right_neighbors.sort(key=lambda nb: nb["x_min"] - lbl["x_max"])
        for nb in right_neighbors[:3]:
            nb_txt = nb["text"].strip(" :：|｜")
            if not nb_txt:
                continue
            if value_regex:
                vm = re.search(value_regex, nb_txt)
                if vm:
                    val = vm.group(1) if vm.lastindex else vm.group(0)
                    dist_pen = max(0.0, (nb["x_min"] - lbl["x_max"]) / 200.0)
                    candidates.append((90.0 - dist_pen + nb["score"], val.strip(), float(nb["score"])))
                    break
            else:
                dist_pen = max(0.0, (nb["x_min"] - lbl["x_max"]) / 200.0)
                candidates.append((90.0 - dist_pen + nb["score"], nb_txt, float(nb["score"])))
                break

        # 3) 紧邻下方文本框（适配表头式/竖排键值卡片）
        if allow_below:
            below_neighbors = [
                nb for nb in scoped
                if nb is not lbl
                and 0.0 < (nb["y_min"] - lbl["y_max"]) <= max(42.0, lbl["h"] * 2.2)
                and (nb["x_max"] >= lbl["x_min"] - 30.0 and nb["x_min"] <= lbl["x_max"] + 160.0)
            ]
            below_neighbors.sort(key=lambda nb: (nb["y_min"] - lbl["y_max"]) + abs(nb["x_min"] - lbl["x_min"]) * 0.3)
            for nb in below_neighbors[:2]:
                nb_txt = nb["text"].strip(" :：|｜")
                if not nb_txt:
                    continue
                if value_regex:
                    vm = re.search(value_regex, nb_txt)
                    if vm:
                        val = vm.group(1) if vm.lastindex else vm.group(0)
                        candidates.append((75.0 + nb["score"], val.strip(), float(nb["score"])))
                        break
                else:
                    candidates.append((75.0 + nb["score"], nb_txt, float(nb["score"])))
                    break

    if not candidates:
        return "", 0.0
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1], round(candidates[0][2], 4)


def _extract_amounts_from_text(text: str) -> list[float]:
    """从单行 OCR 文本中提取所有合理的币值浮点数（忽略 15 位以上税号/票号）。"""
    out: list[float] = []
    for m in re.finditer(r"(?:[¥￥Y羊]\s*)?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))", text):
        raw = m.group(0)
        # 排除明显年份小数误判或超长串
        digits_only = re.sub(r"\D", "", raw)
        if len(digits_only) >= 12:
            continue
        val = _money_to_float(raw)
        if val > 0:
            out.append(val)
    return out


def extract_invoice_fields_spatial(ocr_result: dict) -> dict:
    """结合二维文本框坐标与版面分区（Spatial KIE）高精度抽取中国数电票与增值税发票字段。

    支持：
    - 国家税务总局全电/数电票（左右并排购销方分区）；
    - 传统增值税专票/普票（上下分区：左上购方、中部货物与合计、底部销方）；
    - 手机拍摄与扫描 PDF 产生的单列或轻微歪斜票据。

    返回完整结构化票据字典，并附字段级置信度 `field_confidences` 与低置信度/勾稽预警 `ocr_warnings`。
    """
    lines: list[dict] = ocr_result.get("lines") or []
    visual_rows: list[list[dict]] = ocr_result.get("visual_rows") or group_lines_into_visual_rows(lines)
    full_text = str(ocr_result.get("full_text") or "")
    img_w = float(ocr_result.get("image_width") or max((it["x_max"] for it in lines), default=1000.0))
    img_h = float(ocr_result.get("image_height") or max((it["y_max"] for it in lines), default=700.0))
    avg_conf = float(ocr_result.get("avg_confidence") or 0.0)

    field_confs: dict[str, float] = {}
    warnings: list[str] = []

    # ── 1. 顶部票号 / 发票代码 / 开票日期 ──
    inv_no, inv_no_conf = _find_spatial_value_near_label(
        lines,
        r"发\s*票\s*号\s*码|票\s*号",
        value_regex=r"([0-9A-Za-z-]{8,24})",
    )
    if not inv_no:
        # 兜底扫描 20 位全电票纯数字或 8 位传统发票号（优先上半区）
        for it in lines:
            if it["cy"] <= img_h * 0.45:
                m20 = re.search(r"(?<!\d)(\d{20})(?!\d)", it["text"])
                if m20:
                    inv_no, inv_no_conf = m20.group(1), float(it["score"])
                    break
    if inv_no:
        inv_no = re.sub(r"[^A-Za-z0-9-]", "", inv_no).upper()
        field_confs["invoice_no"] = inv_no_conf

    inv_code, inv_code_conf = _find_spatial_value_near_label(
        lines,
        r"发\s*票\s*代\s*码",
        value_regex=r"(\d{10,12})",
    )
    if inv_code:
        field_confs["invoice_code"] = inv_code_conf

    inv_date_raw, inv_date_conf = _find_spatial_value_near_label(
        lines,
        r"开\s*票\s*日\s*期|日\s*期",
        value_regex=r"(20\d{2}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)",
    )
    inv_date = _normalize_cn_date(inv_date_raw)
    if not inv_date:
        for it in lines:
            d_cand = _normalize_cn_date(it["text"])
            if d_cand:
                inv_date, inv_date_conf = d_cand, float(it["score"])
                break
    if inv_date:
        field_confs["invoice_date"] = inv_date_conf

    # ── 2. 购销方 2D 空间分区（自动识别全电票左右并排 vs 传统专票上下分栏） ──
    buyer_anchors = [it for it in lines if re.search(r"购\s*买\s*方|购\s*货\s*单\s*位", it["text"])]
    seller_anchors = [it for it in lines if re.search(r"销\s*售\s*方|销\s*货\s*单\s*位", it["text"])]

    buyer_name, buyer_name_conf = "", 0.0
    seller_name, seller_name_conf = "", 0.0
    buyer_tax, buyer_tax_conf = "", 0.0
    seller_tax, seller_tax_conf = "", 0.0

    # 2a) 优先直接匹配显式全称标签（「购买方名称」「销售方名称」「购买方...税号」）
    bn_direct, bn_c = _find_spatial_value_near_label(lines, r"购\s*买\s*方\s*名\s*称|购\s*方\s*名\s*称")
    if bn_direct:
        buyer_name, buyer_name_conf = _clean_entity_name(bn_direct), bn_c
    sn_direct, sn_c = _find_spatial_value_near_label(lines, r"销\s*售\s*方\s*名\s*称|销\s*方\s*名\s*称")
    if sn_direct:
        seller_name, seller_name_conf = _clean_entity_name(sn_direct), sn_c

    bt_direct, bt_c = _find_spatial_value_near_label(
        lines,
        r"购\s*买\s*方.*?(?:统一社会信用代码|纳税人识别号|识别号|税号)",
        value_regex=r"([0-9A-HJ-NPQRTUWXY]{15,20})",
    )
    if bt_direct:
        buyer_tax, buyer_tax_conf = bt_direct.upper(), bt_c
    st_direct, st_c = _find_spatial_value_near_label(
        lines,
        r"销\s*售\s*方.*?(?:统一社会信用代码|纳税人识别号|识别号|税号)",
        value_regex=r"([0-9A-HJ-NPQRTUWXY]{15,20})",
    )
    if st_direct:
        seller_tax, seller_tax_conf = st_direct.upper(), st_c

    # 2b) 区域空间推理（解决左右并排或上下分栏下「名称：」「纳税人识别号：」无购/销前缀的情况）
    buyer_x_bounds: Optional[tuple[float, float]] = None
    buyer_y_bounds: Optional[tuple[float, float]] = None
    seller_x_bounds: Optional[tuple[float, float]] = None
    seller_y_bounds: Optional[tuple[float, float]] = None

    if buyer_anchors and seller_anchors:
        ba = buyer_anchors[0]
        sa = seller_anchors[0]
        # 情况 A：数电票左右并排（两者中心 Y 接近，且 X 分居左右）
        if abs(ba["cy"] - sa["cy"]) <= img_h * 0.14 and abs(ba["cx"] - sa["cx"]) >= img_w * 0.20:
            split_x = (ba["x_max"] + sa["x_min"]) / 2.0 if ba["cx"] < sa["cx"] else (sa["x_max"] + ba["x_min"]) / 2.0
            band_top = max(0.0, min(ba["y_min"], sa["y_min"]) - img_h * 0.05)
            band_bot = min(img_h, max(ba["y_max"], sa["y_max"]) + img_h * 0.22)
            if ba["cx"] < sa["cx"]:
                buyer_x_bounds, seller_x_bounds = (0.0, split_x + 12.0), (split_x - 12.0, img_w)
            else:
                seller_x_bounds, buyer_x_bounds = (0.0, split_x + 12.0), (split_x - 12.0, img_w)
            buyer_y_bounds = (band_top, band_bot)
            seller_y_bounds = (band_top, band_bot)
        # 情况 B：传统增值税发票上下分栏（购方在上、销方在下）
        else:
            split_y = (ba["cy"] + sa["cy"]) / 2.0
            if ba["cy"] < sa["cy"]:
                buyer_y_bounds = (max(0.0, ba["y_min"] - img_h * 0.06), split_y)
                seller_y_bounds = (split_y, img_h)
            else:
                seller_y_bounds = (max(0.0, sa["y_min"] - img_h * 0.06), split_y)
                buyer_y_bounds = (split_y, img_h)

    if not buyer_name and (buyer_x_bounds or buyer_y_bounds):
        val, conf = _find_spatial_value_near_label(
            lines, r"名\s*称", x_bounds=buyer_x_bounds, y_bounds=buyer_y_bounds, allow_below=False,
        )
        if val:
            buyer_name, buyer_name_conf = _clean_entity_name(val), conf
    if not seller_name and (seller_x_bounds or seller_y_bounds):
        val, conf = _find_spatial_value_near_label(
            lines, r"名\s*称", x_bounds=seller_x_bounds, y_bounds=seller_y_bounds, allow_below=False,
        )
        if val:
            seller_name, seller_name_conf = _clean_entity_name(val), conf

    if not buyer_tax and (buyer_x_bounds or buyer_y_bounds):
        val, conf = _find_spatial_value_near_label(
            lines,
            r"统一社会信用代码|纳税人识别号|识别号|税\s*号",
            value_regex=r"([0-9A-HJ-NPQRTUWXY]{15,20})",
            x_bounds=buyer_x_bounds,
            y_bounds=buyer_y_bounds,
            allow_below=False,
        )
        if val:
            buyer_tax, buyer_tax_conf = val.upper(), conf
    if not seller_tax and (seller_x_bounds or seller_y_bounds):
        val, conf = _find_spatial_value_near_label(
            lines,
            r"统一社会信用代码|纳税人识别号|识别号|税\s*号",
            value_regex=r"([0-9A-HJ-NPQRTUWXY]{15,20})",
            x_bounds=seller_x_bounds,
            y_bounds=seller_y_bounds,
            allow_below=False,
        )
        if val:
            seller_tax, seller_tax_conf = val.upper(), conf

    # 2c) 通用兜底：按出现顺序抓取全部「名称」与 18 位统一社会信用代码
    if not buyer_name or not seller_name:
        generic_names: list[tuple[str, float]] = []
        for row in visual_rows:
            rtxt = " ".join(tok["text"] for tok in row)
            for m_nm in re.finditer(r"名\s*称\s*[：:]\s*([^\s:：]+(?:有限公司|股份有限公司|集团|工作室|中心|事务所|经营部|公司)?)", rtxt):
                cand = _clean_entity_name(m_nm.group(1))
                if cand and len(cand) >= 2:
                    avg_r = sum(t["score"] for t in row) / len(row)
                    generic_names.append((cand, round(avg_r, 4)))
        if not buyer_name and len(generic_names) >= 1:
            buyer_name, buyer_name_conf = generic_names[0]
        if not seller_name and len(generic_names) >= 2:
            seller_name, seller_name_conf = generic_names[-1]

    if not buyer_tax or not seller_tax:
        all_tax_ids: list[tuple[str, float]] = []
        seen_tids: set[str] = set()
        for it in lines:
            for tm in re.finditer(r"(?<![0-9A-Z])(9[123]\d{6}[0-9A-HJ-NPQRTUWXY]{10})(?![0-9A-Z])", it["text"].upper()):
                code = tm.group(1)
                if code not in seen_tids:
                    seen_tids.add(code)
                    all_tax_ids.append((code, float(it["score"])))
        if not buyer_tax and len(all_tax_ids) >= 1:
            buyer_tax, buyer_tax_conf = all_tax_ids[0]
        if not seller_tax and len(all_tax_ids) >= 2:
            seller_tax, seller_tax_conf = all_tax_ids[-1]

    if buyer_name:
        field_confs["buyer_name"] = buyer_name_conf
    if seller_name:
        field_confs["seller_name"] = seller_name_conf
    if buyer_tax:
        field_confs["buyer_tax_no"] = buyer_tax_conf
    if seller_tax:
        field_confs["seller_tax_no"] = seller_tax_conf

    # ── 3. 金额 / 税额 / 价税合计 2D 行空间抽取与会计交叉勾稽 ──
    total_amount, net_conf = 0.0, 0.0
    tax_amount, tax_conf = 0.0, 0.0
    total_with_tax, gross_conf = 0.0, 0.0

    # 3a) 先找「价税合计 / 小写」行
    for row in visual_rows:
        rtxt = " ".join(tok["text"] for tok in row)
        if re.search(r"价\s*税\s*合\s*计|小\s*写", rtxt):
            # 优先取该行右侧最末的币值框
            row_nums: list[tuple[float, float]] = []
            for tok in row:
                for val in _extract_amounts_from_text(tok["text"]):
                    row_nums.append((val, float(tok["score"])))
            if row_nums:
                total_with_tax, gross_conf = row_nums[-1]
                break

    # 3b) 查找「合 计」行（排除「价税合计」），按左->右对应 [不含税金额, 税额]
    for row in visual_rows:
        rtxt = " ".join(tok["text"] for tok in row)
        if "价税合计" in rtxt.replace(" ", "") or "小写" in rtxt:
            continue
        if re.search(r"合\s*计", rtxt):
            # 优先精确匹配「金额 XXX 税额 YYY」同排标签
            m_net = re.search(r"金\s*额\s*[：:¥￥Y羊]?\s*([0-9,]+\.\d{1,2})", rtxt)
            m_tax = re.search(r"税\s*额\s*[：:¥￥Y羊]?\s*([0-9,]+\.\d{1,2})", rtxt)
            r_score = round(sum(t["score"] for t in row) / len(row), 4)
            if m_net:
                total_amount, net_conf = _money_to_float(m_net.group(1)), r_score
            if m_tax:
                tax_amount, tax_conf = _money_to_float(m_tax.group(1)), r_score
            if total_amount <= 0:
                row_nums = []
                for tok in row:
                    for val in _extract_amounts_from_text(tok["text"]):
                        row_nums.append((val, float(tok["score"])))
                if len(row_nums) >= 2:
                    # 结合增值税税率常识与表头列坐标校验（国内税率上限 13%，不含税金额应 >= 税额）
                    if row_nums[0][0] >= row_nums[1][0]:
                        total_amount, net_conf = row_nums[0]
                        tax_amount, tax_conf = row_nums[1]
                    else:
                        total_amount, net_conf = row_nums[1]
                        tax_amount, tax_conf = row_nums[0]
                elif len(row_nums) == 1:
                    total_amount, net_conf = row_nums[0]
            if total_amount > 0:
                break

    # 3c) 若未在合计行抓到，尝试通过「不含税金额 / 金额」「税额」空间标签邻接定位
    if total_amount <= 0:
        val, conf = _find_spatial_value_near_label(
            lines,
            r"不\s*含\s*税\s*金\s*额|合\s*计\s*金\s*额|金\s*额",
            value_regex=r"([0-9,]+\.\d{1,2})",
            allow_below=True,
        )
        if val:
            total_amount, net_conf = _money_to_float(val), conf
    if tax_amount <= 0:
        val, conf = _find_spatial_value_near_label(
            lines,
            r"合\s*计\s*税\s*额|税\s*额",
            value_regex=r"([0-9,]+\.\d{1,2})",
            allow_below=True,
        )
        if val:
            tax_amount, tax_conf = _money_to_float(val), conf
    if total_with_tax <= 0:
        val, conf = _find_spatial_value_near_label(
            lines,
            r"价\s*税\s*合\s*计|小\s*写",
            value_regex=r"([0-9,]+\.\d{1,2})",
            allow_below=False,
        )
        if val:
            total_with_tax, gross_conf = _money_to_float(val), conf

    # 3d) 会计恒等式交叉推导与校验（不含税金额 + 税额 = 价税合计）
    if total_with_tax <= 0 and total_amount > 0:
        total_with_tax = round(total_amount + tax_amount, 2)
        gross_conf = min(net_conf, tax_conf) if tax_conf > 0 else net_conf
    elif total_amount <= 0 and total_with_tax > 0:
        total_amount = round(max(total_with_tax - tax_amount, 0.0), 2)
        net_conf = min(gross_conf, tax_conf) if tax_conf > 0 else gross_conf
    elif tax_amount <= 0 and total_with_tax > total_amount > 0:
        tax_amount = round(total_with_tax - total_amount, 2)
        tax_conf = min(net_conf, gross_conf)

    if total_amount > 0:
        field_confs["total_amount"] = round(net_conf, 4)
    if tax_amount > 0 or total_amount > 0:
        field_confs["tax_amount"] = round(tax_conf if tax_conf > 0 else net_conf, 4)
    if total_with_tax > 0:
        field_confs["total_with_tax"] = round(gross_conf, 4)

    # ── 4. 发票类型与商品服务项目名称 ──
    compact_text = re.sub(r"\s+", "", full_text)
    is_special = ("专用发票" in compact_text) or ("专票" in compact_text)
    if "专用发票" in compact_text:
        inv_category = "电子发票（增值税专用发票）"
    elif "普通发票" in compact_text:
        inv_category = "电子发票（普通发票）"
    else:
        inv_category = "纸质/扫描增值税发票"

    items: list[dict] = []
    for it in lines:
        m_item = re.search(r"(\*[^*\s]{2,20}\*[^\s,，。]{1,40})", it["text"])
        if m_item:
            items.append({"name": m_item.group(1), "amount": total_amount, "tax_amount": tax_amount, "tax_rate": ""})
            break
    if not items:
        item_val, _ = _find_spatial_value_near_label(lines, r"项目名称|货物或应税劳务", allow_below=True)
        if item_val and not re.search(r"规格型号|单位|数量|单价|金额|税率|税额", item_val):
            items.append({"name": item_val[:60], "amount": total_amount, "tax_amount": tax_amount, "tax_rate": ""})

    # ── 5. 会计勾稽与字段置信度预警 ──
    if total_amount > 0 and total_with_tax > 0 and abs((total_amount + tax_amount) - total_with_tax) > 0.02:
        warnings.append(
            f"金额勾稽存在偏差（不含税 {total_amount:.2f} + 税额 {tax_amount:.2f} ≠ 价税合计 {total_with_tax:.2f}），请复核修正"
        )
    required_labels = {
        "invoice_no": "发票号码",
        "invoice_date": "开票日期",
        "seller_name": "销售方名称",
        "total_amount": "不含税金额",
        "total_with_tax": "价税合计",
    }
    for fkey, flabel in required_labels.items():
        if fkey not in field_confs:
            warnings.append(f"未识别到{flabel}，请手动补充")
        elif field_confs[fkey] < _DEFAULT_LOW_CONF_THRESH:
            warnings.append(f"{flabel}识别置信度较低（{int(field_confs[fkey] * 100)}%），建议人工核对")

    needs_manual_fill = bool(not inv_no or total_with_tax <= 0 or avg_conf < 0.65)
    return {
        "invoice_no": inv_no,
        "invoice_code": inv_code,
        "invoice_date": inv_date or date.today().isoformat(),
        "seller_name": seller_name,
        "seller_tax_no": seller_tax,
        "buyer_name": buyer_name,
        "buyer_tax_no": buyer_tax,
        "total_amount": round(total_amount, 2),
        "tax_amount": round(tax_amount, 2),
        "total_with_tax": round(total_with_tax, 2),
        "invoice_category": inv_category,
        "deductible_tax": bool(is_special),
        "items": items,
        "remark": "",
        "needs_manual_fill": needs_manual_fill,
        "ocr_engine": str(ocr_result.get("engine_name") or ""),
        "ocr_confidence": round(avg_conf, 4),
        "field_confidences": field_confs,
        "ocr_warnings": warnings,
        "ocr_elapsed_ms": float(ocr_result.get("elapsed_ms") or 0.0),
        "rotated_angle": int(ocr_result.get("rotated_angle") or 0),
        "ocr_line_count": len(lines),
    }


# ═════════════════════════════════════════════════════════════════════════════
#  银行回单 / 差旅报销小票离线 OCR 解析与借贷凭证建议
# ═════════════════════════════════════════════════════════════════════════════

_RECEIPT_SUBJECT_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (("差旅", "高铁", "铁路", "火车", "机票", "航空", "酒店", "宾馆", "住宿", "滴滴", "打车", "出租车"), ("6602", "5602"), "管理费用-差旅费"),
    (("餐饮", "餐费", "招待", "饭店", "咖啡", "外卖"), ("6602", "5602"), "管理费用-业务招待费"),
    (("房租", "物业", "水电", "电费", "宽带"), ("6602", "5602"), "管理费用-租赁水电费"),
    (("快递", "物流", "运费", "顺丰", "京东物流"), ("6601", "5601"), "销售费用-运费"),
    (("办公", "耗材", "软件", "云服务", "打印", "文具"), ("6602", "5602"), "管理费用-办公费"),
    (("工资", "薪酬", "社保", "公积金"), ("2211", "6602"), "应付职工薪酬"),
    (("货款", "采购", "供应商"), ("2202", "1405"), "应付账款"),
)


def _resolve_ledger_account(accounts: list[dict], preferred_codes: tuple[str, ...], fallback_code: str, fallback_name: str) -> tuple[str, str]:
    """按优先级在账套科目表中匹配真实启用科目（自动兼容小企业/一般企业准则）。"""
    by_code = {str(a.get("code")): str(a.get("name") or "") for a in (accounts or [])}
    for code in preferred_codes:
        if code in by_code:
            return code, by_code[code]
    if fallback_code in by_code:
        return fallback_code, by_code[fallback_code]
    return fallback_code, fallback_name


def parse_receipt_bytes(
    filename: str,
    content: bytes,
    *,
    ledger_id: Optional[int] = None,
) -> dict:
    """使用离线 PaddleOCR 识别银行转账回单或差旅/费用报销小票，并生成平衡借贷凭证草稿建议。

    支持图片（`.jpg/.jpeg/.png/.webp/.bmp`）与扫描 PDF（`.pdf`），全程零外部 API Key。
    """
    if not isinstance(content, (bytes, bytearray)) or len(content) == 0:
        raise ValueError("上传的回单或小票文件为空，请重新选择")
    raw_bytes = bytes(content)
    fname = os.path.basename(str(filename or "receipt.png"))
    ext = os.path.splitext(fname)[1].lower()

    if ext == ".pdf" or (not ext and raw_bytes.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")):
        ocr_res = run_ocr_on_pdf_bytes(raw_bytes)
        fmt = "pdf_scan"
    elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        ocr_res = run_ocr_on_image_bytes(raw_bytes, auto_rotate=True)
        fmt = "image"
    else:
        raise ValueError("回单/小票暂仅支持 JPG、PNG、WEBP、BMP 图片或 PDF 文件")

    if not ocr_res.get("available"):
        raise RuntimeError(ocr_res.get("error") or "离线 OCR 引擎未就绪，请检查运行环境")

    lines = ocr_res.get("lines") or []
    full_text = str(ocr_res.get("full_text") or "")
    compact = re.sub(r"\s+", "", full_text)
    avg_conf = float(ocr_res.get("avg_confidence") or 0.0)
    field_confs: dict[str, float] = {}
    warnings: list[str] = []

    # 1) 判定单据子类型（银行回单 vs 差旅小票 vs 费用报销小票）
    is_bank_slip = any(k in compact for k in ("银行", "电子回单", "回单", "转账", "付款人", "收款人", "交易流水", "回单编号"))
    is_travel = any(k in compact for k in ("差旅", "高铁", "铁路", "火车", "机票", "航空", "酒店", "住宿", "滴滴", "打车", "出租车"))
    if is_bank_slip:
        receipt_type = "bank_slip"
        receipt_type_label = "银行电子回单"
    elif is_travel:
        receipt_type = "travel_receipt"
        receipt_type_label = "差旅报销小票"
    else:
        receipt_type = "expense_receipt"
        receipt_type_label = "费用报销小票"

    # 2) 提取交易日期、回单号/流水号、付款方/收款方/商户、金额与摘要
    tx_date_raw, tx_date_conf = _find_spatial_value_near_label(
        lines,
        r"交易日期|记账日期|入账日期|日期|时间",
        value_regex=r"(20\d{2}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)",
    )
    tx_date = _normalize_cn_date(tx_date_raw)
    if not tx_date:
        for it in lines:
            dc = _normalize_cn_date(it["text"])
            if dc:
                tx_date, tx_date_conf = dc, float(it["score"])
                break
    if tx_date:
        field_confs["transaction_date"] = tx_date_conf

    ref_no, ref_conf = _find_spatial_value_near_label(
        lines,
        r"回单编号|交易流水号|流水号|凭证号|订单号|单号",
        value_regex=r"([0-9A-Za-z-]{6,32})",
    )
    if ref_no:
        field_confs["reference_no"] = ref_conf

    payer_name, payer_conf = _find_spatial_value_near_label(lines, r"付款人户名|付款人名称|付款人|付款方|付方户名")
    payer_name = _clean_entity_name(payer_name)
    payee_name, payee_conf = _find_spatial_value_near_label(lines, r"收款人户名|收款人名称|收款人|收款方|收方户名|商户名称|商家")
    payee_name = _clean_entity_name(payee_name)

    bank_name = ""
    for b_kw in ("中国工商银行", "中国建设银行", "中国农业银行", "中国银行", "招商银行", "交通银行", "浦发银行", "中信银行", "民生银行", "兴业银行", "平安银行", "光大银行", "邮储银行"):
        if b_kw in compact:
            bank_name = b_kw
            break

    amt_raw, amt_conf = _find_spatial_value_near_label(
        lines,
        r"交易金额|转账金额|实付金额|应付金额|金额（小写）|金额|合\s*计|实\s*付|小\s*写",
        value_regex=r"([0-9,]+\.\d{1,2})",
    )
    amount = _money_to_float(amt_raw)
    if amount <= 0:
        # 兜底取文内出现的最大合理金额
        best_amt, best_c = 0.0, 0.0
        for it in lines:
            for v in _extract_amounts_from_text(it["text"]):
                if v > best_amt:
                    best_amt, best_c = v, float(it["score"])
        amount, amt_conf = best_amt, best_c
    if amount > 0:
        field_confs["amount"] = round(amt_conf, 4)

    summary_val, sum_conf = _find_spatial_value_near_label(lines, r"附言|用途|摘要|备注|商品名称|消费项目")
    summary_val = summary_val[:80] if summary_val else ""
    if summary_val:
        field_confs["summary"] = sum_conf

    # 3) 结合当前账套企业名称判定银行收/付方向与对方户名
    ledger_company = ""
    accounts: list[dict] = []
    if ledger_id:
        try:
            from app.services import AccountService, LedgerService

            ledger_obj = LedgerService.get_by_id(int(ledger_id))
            if ledger_obj:
                ledger_company = str(
                    ledger_obj.get("company") if isinstance(ledger_obj, dict) else getattr(ledger_obj, "company", "")
                ).strip()
            accounts = AccountService.get_all(int(ledger_id)) or []
        except Exception:
            accounts = []

    direction = "expense"
    counterparty_name = payee_name or payer_name
    counterparty_conf = payee_conf if payee_name else payer_conf
    if is_bank_slip:
        if ledger_company and payee_name and (ledger_company in payee_name or payee_name in ledger_company):
            direction = "inflow"
            counterparty_name = payer_name or payee_name
            counterparty_conf = payer_conf if payer_name else payee_conf
        elif ledger_company and payer_name and (ledger_company in payer_name or payer_name in ledger_company):
            direction = "outflow"
            counterparty_name = payee_name or payer_name
            counterparty_conf = payee_conf if payee_name else payer_conf
        elif any(k in compact for k in ("收款回单", "入账通知", "贷记")):
            direction = "inflow"
            counterparty_name = payer_name or payee_name
            counterparty_conf = payer_conf if payer_name else payee_conf
        else:
            direction = "outflow"
            counterparty_name = payee_name or payer_name
            counterparty_conf = payee_conf if payee_name else payer_conf

    if counterparty_name:
        field_confs["counterparty_name"] = round(counterparty_conf, 4)

    # 4) 智能匹配借贷科目并生成平衡凭证草稿预览
    bank_code, bank_acct_name = _resolve_ledger_account(accounts, ("1002", "1001"), "1002", "银行存款")
    cash_code, cash_acct_name = _resolve_ledger_account(accounts, ("1001", "1002"), "1001", "库存现金")
    ar_code, ar_acct_name = _resolve_ledger_account(accounts, ("1122", "1221"), "1122", "应收账款")
    ap_code, ap_acct_name = _resolve_ledger_account(accounts, ("2202", "2241"), "2202", "应付账款")

    search_blob = f"{summary_val} {counterparty_name} {compact[:240]}"
    exp_code, exp_acct_name = _resolve_ledger_account(accounts, ("6602", "5602"), "6602", "管理费用")
    for kws, pref_codes, default_nm in _RECEIPT_SUBJECT_RULES:
        if any(kw in search_blob for kw in kws):
            exp_code, exp_acct_name = _resolve_ledger_account(accounts, pref_codes, pref_codes[0], default_nm)
            break

    voucher_summary = summary_val or (
        f"{receipt_type_label}" + (f" - {counterparty_name}" if counterparty_name else "")
    )
    preview_entries: list[dict] = []
    if direction == "inflow":
        debit_code, debit_name = bank_code, bank_acct_name
        credit_code, credit_name = ar_code, ar_acct_name
    elif direction == "outflow":
        debit_code, debit_name = (exp_code, exp_acct_name) if exp_code != "2202" else (ap_code, ap_acct_name)
        credit_code, credit_name = bank_code, bank_acct_name
    else:
        debit_code, debit_name = exp_code, exp_acct_name
        credit_code, credit_name = (bank_code, bank_acct_name) if is_bank_slip else (cash_code, cash_acct_name)

    if amount > 0:
        preview_entries = [
            {
                "account_code": debit_code,
                "account_name": debit_name,
                "debit": amount,
                "credit": 0.0,
                "summary": voucher_summary,
            },
            {
                "account_code": credit_code,
                "account_name": credit_name,
                "debit": 0.0,
                "credit": amount,
                "summary": voucher_summary,
            },
        ]

    if amount <= 0:
        warnings.append("未识别到有效金额，请手动补充金额后生成凭证")
    if not counterparty_name:
        warnings.append("未识别到对方户名/商户名称，建议补充")
    for fk, fl in (("transaction_date", "交易日期"), ("amount", "金额"), ("counterparty_name", "对方户名")):
        if fk in field_confs and field_confs[fk] < _DEFAULT_LOW_CONF_THRESH:
            warnings.append(f"{fl}置信度较低（{int(field_confs[fk] * 100)}%），请人工核对")

    return {
        "filename": fname,
        "format": fmt,
        "parse_source": "paddleocr_receipt",
        "receipt_type": receipt_type,
        "receipt_type_label": receipt_type_label,
        "direction": direction,
        "transaction_date": tx_date or date.today().isoformat(),
        "payer_name": payer_name,
        "payee_name": payee_name,
        "counterparty_name": counterparty_name,
        "bank_name": bank_name,
        "reference_no": ref_no,
        "amount": round(amount, 2),
        "summary": voucher_summary,
        "suggested_accounts": {
            "debit_account_code": debit_code,
            "debit_account_name": debit_name,
            "credit_account_code": credit_code,
            "credit_account_name": credit_name,
        },
        "preview_entries": preview_entries,
        "ocr_engine": str(ocr_res.get("engine_name") or ""),
        "ocr_confidence": round(avg_conf, 4),
        "field_confidences": field_confs,
        "ocr_warnings": warnings,
        "ocr_elapsed_ms": float(ocr_res.get("elapsed_ms") or 0.0),
        "rotated_angle": int(ocr_res.get("rotated_angle") or 0),
        "needs_manual_fill": bool(amount <= 0 or avg_conf < 0.65),
        "guide_message": f"{ocr_res.get('engine_name') or 'PaddleOCR'} 离线识别完成（置信度 {int(avg_conf * 100)}%）",
    }


# ═════════════════════════════════════════════════════════════════════════════
#  OCR v2 增强能力：红章检测与核验 / 扫描版银行流水表格抽取 / 文档结构化转 Markdown
# ═════════════════════════════════════════════════════════════════════════════

def _company_core_name(name: str) -> str:
    """提取企业名称核心字号（剥离省市行政后缀与公司组织形式，便于印章比对）。"""
    s = re.sub(r"[\s（）()·\-_]+", "", str(name or "").strip())
    s = re.sub(r"(?:有限责任公司|股份有限公司|有限公司|集团公司|集团|分公司|发票专用章|财务专用章|合同专用章|公章)$", "", s)
    return s


def _detect_and_read_seal_pil(
    pil_img,
    expected_seller: Optional[str] = None,
    expected_tax_no: Optional[str] = None,
) -> dict:
    """借鉴 PaddleOCR SealRecognition 思路，基于 HSV 双区间红色掩膜定位印章并核验印文与销方/税号。"""
    import cv2
    import numpy as np
    from PIL import Image

    empty_res = {
        "has_seal": False,
        "seal_text": "",
        "seal_tax_no": "",
        "seal_verified": None,
        "seal_status": "missing",
        "seal_warning": "未检测到红色发票专用章或财务印章",
        "seal_confidence": 0.0,
        "seal_bbox": None,
    }

    prepped = _preprocess_pil_image(pil_img, max_side=_MAX_IMAGE_SIDE)
    try:
        rgb = np.asarray(prepped, dtype=np.uint8)
        img_h, img_w = rgb.shape[:2]
        img_area = float(img_h * img_w)
        if img_area <= 0:
            return empty_res

        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        # HSV 双区间红色掩膜（覆盖朱红、大红、暗红与紫红印泥，排除浅粉/棕黄背景）
        mask1 = cv2.inRange(hsv, np.array([0, 65, 55], dtype=np.uint8), np.array([12, 255, 255], dtype=np.uint8))
        mask2 = cv2.inRange(hsv, np.array([162, 65, 55], dtype=np.uint8), np.array([180, 255, 255], dtype=np.uint8))
        red_mask = cv2.bitwise_or(mask1, mask2)

        # 剥离中国增值税发票常见的红色横竖表格边框线，避免印章与红色表框粘连为整页大轮廓
        h_len = max(45, int(img_w * 0.08))
        v_len = max(45, int(img_h * 0.08))
        h_lines = cv2.morphologyEx(red_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1)))
        v_lines = cv2.morphologyEx(red_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len)))
        grid_mask = cv2.dilate(cv2.bitwise_or(h_lines, v_lines), np.ones((3, 3), dtype=np.uint8), iterations=1)
        seal_mask = cv2.subtract(red_mask, grid_mask)

        # 轻度形态学闭运算连接印章环形边框与内部文字
        k_size = max(5, min(13, int(round(min(img_w, img_h) * 0.012)) | 1))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_size, k_size))
        closed = cv2.morphologyEx(seal_mask, cv2.MORPH_CLOSE, kernel)

        contours, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        candidates: list[tuple[float, tuple[int, int, int, int]]] = []
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            if w < 54 or h < 44:
                continue
            # 排除整页红框外边框或极宽横幅红字标题
            if w > img_w * 0.45 or h > img_h * 0.45:
                continue
            aspect = float(w) / float(max(1, h))
            if not (0.50 <= aspect <= 3.10):
                continue
            box_area = float(w * h)
            if box_area < img_area * 0.002:
                continue
            roi_red = seal_mask[y : y + h, x : x + w]
            red_density = float(np.count_nonzero(roi_red)) / box_area
            if not (0.04 <= red_density <= 0.88):
                continue
            # 内部中心区域存在红色像素（五角星/税号/印章字样），过滤纯空心红框
            inner = roi_red[int(h * 0.16) : int(h * 0.84), int(w * 0.16) : int(w * 0.84)]
            inner_density = float(np.count_nonzero(inner)) / float(max(1, inner.size))
            if inner_density < 0.015:
                continue
            # 综合圆形/椭圆度与红墨密度打分（印章通常宽厚且红墨分布均匀）
            score = red_density * 100.0 + inner_density * 80.0 + min(box_area / img_area, 0.06) * 200.0
            candidates.append((score, (x, y, w, h)))

        if not candidates:
            return empty_res

        candidates.sort(key=lambda item: item[0], reverse=True)
        # 简单去重高度重叠的嵌套候选框
        dedup_candidates: list[tuple[float, tuple[int, int, int, int]]] = []
        for sc, box in candidates:
            bx, by, bw, bh = box
            duplicate = False
            for _, (ex, ey, ew, eh) in dedup_candidates:
                ix1, iy1 = max(bx, ex), max(by, ey)
                ix2, iy2 = min(bx + bw, ex + ew), min(by + bh, ey + eh)
                if ix2 > ix1 and iy2 > iy1:
                    inter = float((ix2 - ix1) * (iy2 - iy1))
                    if inter / float(min(bw * bh, ew * eh)) >= 0.70:
                        duplicate = True
                        break
            if not duplicate:
                dedup_candidates.append((sc, box))

        best_seal: Optional[dict] = None

        for _, (x, y, w, h) in dedup_candidates[:5]:
            pad = max(8, int(min(w, h) * 0.08))
            x1 = max(0, x - pad)
            y1 = max(0, y - pad)
            x2 = min(img_w, x + w + pad)
            y2 = min(img_h, y + h + pad)

            # 提取去表线后的纯红墨通道渲染在纯白底板上，彻底消除黑色票面文字与红表框干扰
            roi_mask = seal_mask[y1:y2, x1:x2]
            clean_crop = np.full((y2 - y1, x2 - x1, 3), 255, dtype=np.uint8)
            clean_crop[roi_mask > 0] = (24, 24, 24)

            crop_pil = Image.fromarray(clean_crop, mode="RGB")
            if min(crop_pil.size) < 260:
                scale = 260.0 / float(max(1, min(crop_pil.size)))
                crop_pil = crop_pil.resize(
                    (max(1, int(crop_pil.width * scale)), max(1, int(crop_pil.height * scale))),
                    Image.Resampling.BICUBIC,
                )

            try:
                ocr_crop = run_ocr_on_pil_image(crop_pil, auto_rotate=False)
            finally:
                crop_pil.close()

            lines = ocr_crop.get("lines") or []
            seal_text = " ".join(it["text"] for it in lines if it.get("text")).strip()
            seal_conf = float(ocr_crop.get("avg_confidence") or 0.0)
            seal_tax = ""
            m_tax = re.search(r"([0-9A-HJ-NPQRTUWXY]{15,20})", seal_text.upper().replace(" ", ""))
            if m_tax:
                seal_tax = m_tax.group(1)

            # 对仅有一两处孤立红点却无任何印章文字特征的伪候选继续筛查下一个候选
            has_seal_kw = any(k in seal_text for k in ("章", "发票", "专用", "财务", "公司", "银行", "业务")) or bool(seal_tax)
            if not has_seal_kw and len(candidates) > 1 and not seal_text:
                continue

            cur = {
                "has_seal": True,
                "seal_text": seal_text,
                "seal_tax_no": seal_tax,
                "seal_confidence": round(seal_conf, 4),
                "seal_bbox": [int(x1), int(y1), int(x2), int(y2)],
            }
            if best_seal is None or (len(seal_text) > len(best_seal["seal_text"])):
                best_seal = cur
            if has_seal_kw and seal_conf >= 0.75:
                break

        if best_seal is None:
            return empty_res

        seal_text = best_seal["seal_text"]
        seal_tax = best_seal["seal_tax_no"]
        seal_conf = best_seal["seal_confidence"]
        exp_seller_core = _company_core_name(expected_seller or "")
        exp_tax_clean = re.sub(r"[^0-9A-Z]", "", str(expected_tax_no or "").upper())

        seal_verified: Optional[bool] = None
        seal_status = "unreadable"
        seal_warning = ""

        if not seal_text:
            seal_verified = None
            seal_status = "unreadable"
            seal_warning = "检测到红色印章轮廓，但印文较模糊，请人工目视核对印章"
        else:
            tax_match: Optional[bool] = None
            if exp_tax_clean and seal_tax:
                tax_match = (seal_tax == exp_tax_clean) or (
                    len(seal_tax) == len(exp_tax_clean)
                    and sum(a == b for a, b in zip(seal_tax, exp_tax_clean)) >= len(exp_tax_clean) - 1
                )

            seller_match: Optional[bool] = None
            seal_compact = re.sub(r"\s+", "", seal_text)
            if exp_seller_core and len(exp_seller_core) >= 2:
                if exp_seller_core in seal_compact:
                    seller_match = True
                else:
                    # 允许环形印章部分字符折行/缺字，统计核心字号连续或字符命中比例
                    overlap_chars = sum(1 for ch in set(exp_seller_core) if ch in seal_compact)
                    ratio = overlap_chars / float(max(1, len(set(exp_seller_core))))
                    if ratio >= 0.60:
                        seller_match = True
                    elif any(k in seal_compact for k in ("公司", "集团", "科技", "银行", "实业", "贸易", "网络", "咨询")) and ratio < 0.30:
                        seller_match = False

            if tax_match is False or seller_match is False:
                seal_verified = False
                seal_status = "mismatch"
                if tax_match is False:
                    seal_warning = f"红章税号（{seal_tax}）与票面销方税号（{exp_tax_clean}）不一致，请重点核查！"
                else:
                    seal_warning = f"红章印文（{seal_text[:36]}）与票面销方（{expected_seller}）不符，请重点核查！"
            elif tax_match is True or seller_match is True:
                seal_verified = True
                seal_status = "verified"
                seal_warning = ""
            elif any(k in seal_compact for k in ("发票专用章", "财务专用章", "专用章", "公章", "回单")):
                # 检测到合规印章名称且无矛盾冲突
                if not exp_seller_core and not exp_tax_clean:
                    seal_verified = True
                    seal_status = "verified"
                    seal_warning = ""
                else:
                    # 有预期销方但仅读出「发票专用章」，保守提示人工复核印章抬头
                    seal_verified = True if seal_conf >= 0.80 else None
                    seal_status = "verified" if seal_verified else "unreadable"
                    seal_warning = "" if seal_verified else "检测到发票专用章，建议目视核对印章公司名称"
            else:
                seal_verified = None
                seal_status = "unreadable"
                seal_warning = f"检测到红色印章（识别片段：{seal_text[:28]}），建议人工确认"

        return {
            "has_seal": True,
            "seal_text": seal_text,
            "seal_tax_no": seal_tax,
            "seal_verified": seal_verified,
            "seal_status": seal_status,
            "seal_warning": seal_warning,
            "seal_confidence": seal_conf,
            "seal_bbox": best_seal["seal_bbox"],
        }
    finally:
        prepped.close()


def detect_and_read_seal(
    image_bytes: bytes,
    expected_seller: Optional[str] = None,
    expected_tax_no: Optional[str] = None,
) -> dict:
    """对图片或单页扫描 PDF 执行轻量红色印章检测、文字识别与销方/税号交叉核验。

    返回：`{has_seal, seal_text, seal_tax_no, seal_verified, seal_status, seal_warning, seal_confidence, seal_bbox}`。
    """
    if not image_bytes:
        return {
            "has_seal": False,
            "seal_text": "",
            "seal_tax_no": "",
            "seal_verified": None,
            "seal_status": "missing",
            "seal_warning": "未提供有效票据图像",
            "seal_confidence": 0.0,
            "seal_bbox": None,
        }

    from PIL import Image

    # 若传入扫描版 PDF 字节流，先渲染首帧送检
    if image_bytes.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-"):
        try:
            import pymupdf

            with pymupdf.open(stream=image_bytes, filetype="pdf") as doc:
                if len(doc) == 0:
                    raise ValueError("PDF 无页面")
                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(2.2, 2.2), alpha=False)
                pil_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                del pix
            shrink_pymupdf_store()
            try:
                return _detect_and_read_seal_pil(pil_img, expected_seller=expected_seller, expected_tax_no=expected_tax_no)
            finally:
                pil_img.close()
        except Exception as exc:
            shrink_pymupdf_store()
            logger.debug("PDF 红章首帧渲染回落: %s", exc)
            return {
                "has_seal": False,
                "seal_text": "",
                "seal_tax_no": "",
                "seal_verified": None,
                "seal_status": "missing",
                "seal_warning": "未能提取 PDF 图像进行印章检测",
                "seal_confidence": 0.0,
                "seal_bbox": None,
            }

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            return _detect_and_read_seal_pil(img, expected_seller=expected_seller, expected_tax_no=expected_tax_no)
    except Exception as exc:
        logger.debug("图片红章检测回落: %s", exc)
        return {
            "has_seal": False,
            "seal_text": "",
            "seal_tax_no": "",
            "seal_verified": None,
            "seal_status": "missing",
            "seal_warning": "图片无法解码，跳过印章核验",
            "seal_confidence": 0.0,
            "seal_bbox": None,
        }


# ── 扫描版银行流水表格列头映射词表（借鉴 PP-StructureV3 表格行列聚类思路） ──
_BANK_COL_PATTERNS: tuple[tuple[str, str], ...] = (
    ("date", r"交易日期|记账日期|入账日期|交易时间|日期"),
    ("summary", r"交易摘要|摘要|用途|附言|业务类型|备注"),
    ("counterparty", r"对方户名|对方名称|对方账户名称|收付款人|交易对手|往来户名|户名"),
    ("income", r"收入金额|贷方发生额|收入|贷方|存入|转入"),
    ("expense", r"支出金额|借方发生额|支出|借方|支取|转出"),
    ("amount", r"交易金额|发生额|金额"),
    ("balance", r"账户余额|本次余额|余额|结余"),
    ("reference_no", r"交易流水号|流水号|凭证号|参考号"),
)


def _match_bank_header_col(text_val: str) -> Optional[str]:
    """识别单元格文本是否属于银行流水标准表头列，返回规范列键名。"""
    clean = re.sub(r"[\s()（）:/：]+", "", str(text_val or ""))
    if not clean or len(clean) > 16:
        return None
    for col_key, pattern in _BANK_COL_PATTERNS:
        if re.search(pattern, clean):
            return col_key
    return None


def _parse_signed_amount(raw: str) -> Optional[float]:
    """解析可能带正负号与千分位的银行流水金额单元格文本。"""
    txt = str(raw or "").strip()
    if not txt or txt in ("-", "—", "--", "0", "0.00", "0.0"):
        return 0.0 if txt in ("0", "0.00", "0.0") else None
    cleaned = re.sub(r"[¥￥元,\s，]", "", txt).replace("。", ".").replace("．", ".")
    m = re.search(r"([+-]?\d+(?:\.\d{1,2})?)", cleaned)
    if not m:
        return None
    try:
        return round(float(m.group(1)), 2)
    except ValueError:
        return None


def extract_bank_statement_table(
    filename: str,
    content: bytes,
    *,
    max_pages: int = 10,
    actor: Optional[dict] = None,
    ledger_id: Optional[int] = None,
) -> dict:
    """借鉴 PP-StructureV3 思路，对多页扫描版银行流水 PDF 或图片执行 2D 行列坐标聚类表格抽取（传入 `actor` 时扣减月度 OCR 额度）。

    返回标准化对账单结构：`{filename, format, bank_name, account_no, columns_detected,
    rows: [{date, summary, counterparty, income, expense, balance, reference_no, confidence}],
    row_count, total_income, total_expense, confidence, ocr_engine, elapsed_ms, warnings}`。
    """
    t0 = time.perf_counter()
    if not isinstance(content, (bytes, bytearray)) or len(content) == 0:
        raise ValueError("上传的银行流水文件为空，请重新选择")
    raw_bytes = bytes(content)
    if len(raw_bytes) > _MAX_IMAGE_BYTES:
        raise ValueError("银行流水文件大小超过 20 MB 安全上限")
    if actor is not None:
        from app.services.entitlement_service import EntitlementService
        EntitlementService.consume_ocr_quota(actor, ledger_id=ledger_id)

    fname = os.path.basename(str(filename or "bank_statement.pdf"))
    ext = os.path.splitext(fname)[1].lower()
    if ext == ".pdf" or (not ext and raw_bytes.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")):
        ocr_res = run_ocr_on_pdf_bytes(raw_bytes, max_pages=max_pages, dpi=180)
        fmt = "pdf_scan"
    elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        ocr_res = run_ocr_on_image_bytes(raw_bytes, auto_rotate=True)
        fmt = "image"
    else:
        raise ValueError("扫描银行流水仅支持 PDF 或 JPG/PNG/WEBP/BMP 图片")

    if not ocr_res.get("available"):
        raise RuntimeError(ocr_res.get("error") or "离线 OCR 引擎未就绪")

    visual_rows = ocr_res.get("visual_rows") or []
    full_text = str(ocr_res.get("full_text") or "")
    compact = re.sub(r"\s+", "", full_text)
    warnings: list[str] = []

    # 提取银行名称与账号元信息
    bank_name = ""
    for b_kw in ("中国工商银行", "中国建设银行", "中国农业银行", "中国银行", "招商银行", "交通银行", "浦发银行", "中信银行", "民生银行", "兴业银行", "平安银行", "光大银行", "邮储银行"):
        if b_kw in compact:
            bank_name = b_kw
            break
    account_no = ""
    m_acct = re.search(r"(?:账号|卡号|账户)\s*[：:]\s*([0-9*\-]{8,28})", full_text)
    if m_acct:
        account_no = m_acct.group(1)

    # 1) 定位银行流水表头行并构建 2D 列中心坐标映射
    header_row_idx = -1
    col_centers: dict[str, float] = {}
    columns_detected: dict[str, str] = {}
    for r_idx, row in enumerate(visual_rows):
        matched_in_row: dict[str, tuple[float, str]] = {}
        for tok in row:
            ck = _match_bank_header_col(tok["text"])
            if ck and ck not in matched_in_row:
                matched_in_row[ck] = (float(tok["cx"]), tok["text"])
        if len(matched_in_row) >= 3 and ("date" in matched_in_row or "income" in matched_in_row or "expense" in matched_in_row or "balance" in matched_in_row):
            header_row_idx = r_idx
            for ck, (cx, label_txt) in matched_in_row.items():
                col_centers[ck] = cx
                columns_detected[ck] = label_txt
            break

    # 2) 按列 X 坐标区间解析表头下方所有交易数据行
    sorted_cols = sorted(col_centers.items(), key=lambda kv: kv[1])
    parsed_rows: list[dict] = []
    start_idx = header_row_idx + 1 if header_row_idx >= 0 else 0

    for row in visual_rows[start_idx:]:
        row_joined = " ".join(tok["text"] for tok in row).strip()
        row_compact = re.sub(r"\s+", "", row_joined)
        if not row_compact:
            continue
        # 跳过分页重复表头与页脚汇总行
        hdr_hits = sum(1 for tok in row if _match_bank_header_col(tok["text"]) is not None)
        if hdr_hits >= 3:
            continue
        if re.search(r"^(?:合计|总计|小计|本期合计|打印时间|打印日期|第\d+页|共\d+笔)", row_compact):
            continue

        buckets: dict[str, list[str]] = {}
        row_scores: list[float] = []
        if sorted_cols:
            for tok in row:
                cx = float(tok["cx"])
                nearest_col = min(sorted_cols, key=lambda kv: abs(cx - kv[1]))[0]
                buckets.setdefault(nearest_col, []).append(tok["text"])
                row_scores.append(float(tok["score"]))
        else:
            # 无表头兜底：按日期/文字/数值顺序归类
            for tok in row:
                t = tok["text"]
                row_scores.append(float(tok["score"]))
                if not buckets.get("date") and _normalize_cn_date(t):
                    buckets["date"] = [t]
                elif _parse_signed_amount(t) is not None and re.search(r"\d+\.\d{2}", t):
                    if "income" not in buckets:
                        buckets["income"] = [t]
                    elif "expense" not in buckets:
                        buckets["expense"] = [t]
                    else:
                        buckets["balance"] = [t]
                else:
                    buckets.setdefault("summary", []).append(t)

        tx_date = _normalize_cn_date(" ".join(buckets.get("date") or []))
        # 若日期列未命中但首列带日期，补偿提取
        if not tx_date and row:
            tx_date = _normalize_cn_date(row[0]["text"])

        summary_txt = " ".join(buckets.get("summary") or []).strip()
        cp_txt = " ".join(buckets.get("counterparty") or []).strip()
        ref_txt = " ".join(buckets.get("reference_no") or []).strip()

        inc_val = _parse_signed_amount(" ".join(buckets.get("income") or []))
        exp_val = _parse_signed_amount(" ".join(buckets.get("expense") or []))
        amt_val = _parse_signed_amount(" ".join(buckets.get("amount") or []))
        bal_val = _parse_signed_amount(" ".join(buckets.get("balance") or []))

        income = abs(inc_val) if inc_val is not None and inc_val > 0 else 0.0
        expense = abs(exp_val) if exp_val is not None and exp_val > 0 else 0.0
        if income == 0.0 and expense == 0.0 and amt_val is not None and amt_val != 0.0:
            if amt_val > 0:
                income = amt_val
            else:
                expense = abs(amt_val)
        balance = float(bal_val) if bal_val is not None else 0.0

        # 多行折行摘要/户名续行合并到上一笔记录
        if not tx_date and income == 0.0 and expense == 0.0 and balance == 0.0:
            if parsed_rows and (summary_txt or cp_txt):
                if summary_txt:
                    parsed_rows[-1]["summary"] = (parsed_rows[-1]["summary"] + " " + summary_txt).strip()
                if cp_txt:
                    parsed_rows[-1]["counterparty"] = (parsed_rows[-1]["counterparty"] + " " + cp_txt).strip()
            continue

        # 过滤非交易噪声行（既无日期又无收支金额）
        if not tx_date and income == 0.0 and expense == 0.0:
            continue

        row_conf = round(sum(row_scores) / max(1, len(row_scores)), 4)
        parsed_rows.append({
            "date": tx_date,
            "summary": summary_txt or ("银行收款" if income > 0 else "银行付款"),
            "counterparty": cp_txt,
            "income": round(income, 2),
            "expense": round(expense, 2),
            "balance": round(balance, 2),
            "reference_no": ref_txt,
            "confidence": row_conf,
        })

    if not parsed_rows:
        warnings.append("未能从文件中解析出标准银行流水交易行，请确认图片清晰且包含日期与收支列")
    elif header_row_idx < 0:
        warnings.append("未检测到显式中文表头，已按坐标启发式推断列顺序，请导入前核对收入/支出方向")

    avg_conf = (
        round(sum(r["confidence"] for r in parsed_rows) / len(parsed_rows), 4)
        if parsed_rows
        else float(ocr_res.get("avg_confidence") or 0.0)
    )
    total_income = round(sum(r["income"] for r in parsed_rows), 2)
    total_expense = round(sum(r["expense"] for r in parsed_rows), 2)
    return {
        "filename": fname,
        "format": fmt,
        "bank_name": bank_name,
        "account_no": account_no,
        "columns_detected": columns_detected,
        "rows": parsed_rows,
        "row_count": len(parsed_rows),
        "total_income": total_income,
        "total_expense": total_expense,
        "confidence": avg_conf,
        "ocr_engine": str(ocr_res.get("engine_name") or ""),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "warnings": warnings,
    }


def _classify_doc_type(text_blob: str) -> str:
    """根据文档正文关键特征自动判别财务文档类型。"""
    c = re.sub(r"\s+", "", str(text_blob or ""))
    if any(k in c for k in ("增值税专用发票", "电子发票", "发票号码", "价税合计")):
        return "invoice"
    if any(k in c for k in ("交易明细", "银行对账单", "贷方发生额", "借方发生额", "账户余额")):
        return "bank_statement"
    if any(k in c for k in ("电子回单", "付款人户名", "收款人户名", "差旅报销")):
        return "receipt"
    if any(k in c for k in ("甲方", "乙方", "合同编号", "违约责任", "服务协议", "采购合同", "租赁合同")):
        return "contract"
    if any(k in c for k in ("管理办法", "报销制度", "财务制度", "审批流程", "税务政策", "会计准则")):
        return "policy"
    return "general"


def _visual_rows_to_markdown(visual_rows: list[list[dict]]) -> str:
    """将单页 OCR 视觉行列表还原为带标题、段落与自动 Markdown 表格的结构化文档。"""
    if not visual_rows:
        return ""
    all_heights = [float(t["h"]) for row in visual_rows for t in row if float(t.get("h") or 0) > 1.0]
    med_h = statistics.median(all_heights) if all_heights else 20.0

    md_blocks: list[str] = []
    table_buf: list[list[str]] = []

    def _flush_table():
        """将缓冲的多列对齐视觉行刷写为标准 GFM Markdown 表格。"""
        nonlocal table_buf
        if len(table_buf) >= 2:
            col_cnt = max(len(r) for r in table_buf)
            norm = [r + [""] * (col_cnt - len(r)) for r in table_buf]
            hdr = "| " + " | ".join(c.replace("|", "\\|") for c in norm[0]) + " |"
            sep = "| " + " | ".join("---" for _ in range(col_cnt)) + " |"
            body = ["| " + " | ".join(c.replace("|", "\\|") for c in r) + " |" for r in norm[1:]]
            md_blocks.append("\n".join([hdr, sep] + body))
        elif len(table_buf) == 1:
            md_blocks.append("  ".join(table_buf[0]))
        table_buf = []

    for row in visual_rows:
        cells = [t["text"].strip() for t in row if t.get("text", "").strip()]
        if not cells:
            continue
        row_h = max(float(t.get("h") or 0.0) for t in row)
        joined = " ".join(cells)

        # 3 列及以上横向分隔行归入表格缓冲区
        if len(cells) >= 3:
            table_buf.append(cells)
            continue

        _flush_table()
        # 标题判别：字高显著大于正文或符合标准中文章节编号
        if (len(cells) == 1 and row_h >= med_h * 1.32 and len(joined) <= 40) or re.match(
            r"^(?:第[一二三四五六七八九十百\d]+[章节条]|[一二三四五六七八九十]+、|\d+\.\s*[\u4e00-\u9fff])",
            joined,
        ):
            prefix = "## " if row_h >= med_h * 1.32 else "### "
            md_blocks.append(f"{prefix}{joined}")
        else:
            md_blocks.append(joined)

    _flush_table()
    return "\n\n".join(md_blocks)


def doc_to_markdown(
    filename: str,
    content: bytes,
    *,
    max_pages: int = 10,
) -> dict:
    """借鉴 PaddleOCR-VL 统一文档解析范式，将合同/制度/发票/扫描 PDF/图片转为带页码锚点的结构化 Markdown。

    每页自动插入 `<!-- page: N -->` 锚点并保留阅读顺序、标题层级、Markdown 表格与红章核验摘要，
    返回 `{filename, markdown, pages, page_count, doc_type, has_seal, seal_info, confidence, ocr_engine, elapsed_ms}`。
    """
    t0 = time.perf_counter()
    if not isinstance(content, (bytes, bytearray)) or len(content) == 0:
        raise ValueError("上传文档内容为空")
    raw_bytes = bytes(content)
    fname = os.path.basename(str(filename or "document"))
    ext = os.path.splitext(fname)[1].lower()

    pages_out: list[dict] = []
    ocr_engine_used = ""
    seal_info: dict = {
        "has_seal": False,
        "seal_text": "",
        "seal_tax_no": "",
        "seal_verified": None,
        "seal_status": "missing",
        "seal_warning": "",
        "seal_confidence": 0.0,
        "seal_bbox": None,
    }

    if ext in (".md", ".txt", ".csv"):
        decoded = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                decoded = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        pages_out.append({"page": 1, "markdown": decoded.strip(), "text": decoded.strip(), "confidence": 1.0})

    elif ext == ".pdf" or (not ext and raw_bytes.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")):
        from PIL import Image
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw_bytes))
        total_pages = min(len(reader.pages), max(1, int(max_pages)))

        # 按页检查：有文字层直接保留，纯图片扫描页自动经 PyMuPDF + PaddleOCR 光栅化识别
        fitz_doc = None
        try:
            import pymupdf

            fitz_doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
        except Exception:
            fitz_doc = None

        try:
            for p_idx in range(total_pages):
                p_num = p_idx + 1
                native_txt = ""
                if fitz_doc is not None and p_idx < len(fitz_doc):
                    try:
                        native_txt = (fitz_doc[p_idx].get_text("text") or "").strip()
                    except Exception:
                        native_txt = ""
                if len(native_txt) < 25:
                    pypdf_txt = (reader.pages[p_idx].extract_text() or "").strip()
                    if len(pypdf_txt) > len(native_txt):
                        native_txt = pypdf_txt
                if len(native_txt) >= 25:
                    # 原生文字页：规范段落并尝试保留空白分列为表格
                    lines_raw = [ln.strip() for ln in native_txt.splitlines() if ln.strip()]
                    md_lines: list[str] = []
                    for ln in lines_raw:
                        if re.match(r"^(?:第[一二三四五六七八九十百\d]+[章节条]|[一二三四五六七八九十]+、)", ln):
                            md_lines.append(f"### {ln}")
                        else:
                            md_lines.append(ln)
                    pages_out.append({
                        "page": p_num,
                        "markdown": "\n\n".join(md_lines),
                        "text": native_txt,
                        "confidence": 1.0,
                    })
                elif fitz_doc is not None and p_idx < len(fitz_doc) and is_ocr_available():
                    pix = fitz_doc[p_idx].get_pixmap(matrix=pymupdf.Matrix(180.0 / 72.0, 180.0 / 72.0), alpha=False)
                    pil_pg = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    del pix
                    try:
                        ocr_pg = run_ocr_on_pil_image(pil_pg, auto_rotate=True)
                        if ocr_pg.get("engine_name"):
                            ocr_engine_used = ocr_pg["engine_name"]
                        if p_idx == 0:
                            seal_info = _detect_and_read_seal_pil(pil_pg)
                        md_pg = _visual_rows_to_markdown(ocr_pg.get("visual_rows") or [])
                        pages_out.append({
                            "page": p_num,
                            "markdown": md_pg,
                            "text": str(ocr_pg.get("full_text") or ""),
                            "confidence": float(ocr_pg.get("avg_confidence") or 0.0),
                        })
                    finally:
                        pil_pg.close()
                else:
                    pages_out.append({"page": p_num, "markdown": native_txt, "text": native_txt, "confidence": 0.5 if native_txt else 0.0})

            # 若第 1 页是原生文字 PDF 也尝试检测是否附带红章图片
            if not seal_info.get("has_seal") and fitz_doc is not None and len(fitz_doc) > 0:
                pix0 = fitz_doc[0].get_pixmap(matrix=pymupdf.Matrix(1.8, 1.8), alpha=False)
                p0_img = Image.frombytes("RGB", (pix0.width, pix0.height), pix0.samples)
                del pix0
                try:
                    seal_info = _detect_and_read_seal_pil(p0_img)
                finally:
                    p0_img.close()
        finally:
            if fitz_doc is not None:
                fitz_doc.close()
            shrink_pymupdf_store()
            gc.collect()

    elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        ocr_res = run_ocr_on_image_bytes(raw_bytes, auto_rotate=True)
        ocr_engine_used = str(ocr_res.get("engine_name") or "")
        seal_info = detect_and_read_seal(raw_bytes)
        md_page = _visual_rows_to_markdown(ocr_res.get("visual_rows") or [])
        pages_out.append({
            "page": 1,
            "markdown": md_page,
            "text": str(ocr_res.get("full_text") or ""),
            "confidence": float(ocr_res.get("avg_confidence") or 0.0),
        })
    else:
        raise ValueError("文档转 Markdown 暂仅支持 PDF、图片（JPG/PNG/WEBP/BMP）、Markdown 与 TXT 文件")

    md_parts: list[str] = []
    for pg in pages_out:
        md_parts.append(f"<!-- page: {pg['page']} -->\n{pg['markdown']}".strip())
    if seal_info.get("has_seal"):
        seal_summary = seal_info.get("seal_text") or "已检测到红色印章"
        md_parts.append(f"> 印章核验摘要：{seal_summary}")

    full_md = "\n\n".join(md_parts).strip()
    full_plain = "\n".join(pg["text"] for pg in pages_out)
    avg_conf = (
        round(sum(pg["confidence"] for pg in pages_out) / len(pages_out), 4)
        if pages_out
        else 0.0
    )
    return {
        "filename": fname,
        "markdown": full_md,
        "pages": pages_out,
        "page_count": len(pages_out),
        "doc_type": _classify_doc_type(full_plain),
        "has_seal": bool(seal_info.get("has_seal")),
        "seal_info": seal_info,
        "confidence": avg_conf,
        "ocr_engine": ocr_engine_used,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
