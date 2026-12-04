"""通用 PDF 报表导出工具（全链路使用本地随仓开源可商用中文字体，禁止嵌入商业版权字体）"""
import os


def resolve_commercial_safe_cjk_font() -> str:
    """注册并返回可安全商用的开源中文字体名称。

    查找顺序（仅允许开源免费可商用字库，严禁加载 Windows 专有商业字体）：
    1. 仓库后端私有字体目录 `app/assets/fonts/LXGWNeoXiHeiPlus.ttf`（霞鹜新晰黑 Plus v1.309，
       IPA Font License v1.0，免费可商用，总计 33,520 个 Unicode 映射（其中 31,765 个位于 BMP 平面 U+0000–U+FFFF），
       支持 ReportLab 子集嵌入，彻底消除 `STSong-Light` 遭遇扩展字后截断后续文本的缺陷；
       物理隔离于 `app/static/` 之外避免暴露给前端，授权全文见 `app/assets/fonts/licenses/`）；
    2. 宿主机已安装的开源 CJK 字体（Noto Sans SC / Source Han Sans SC / WenQuanYi）；
    3. 兜底回退至 ReportLab 内置非嵌入 CID 字体 `STSong-Light`（不打包商业字库字节流）。

    注：PDF 32000-1 §9.10.3 规范支持 UTF-16BE 代理对，当前仅受限于 ReportLab 4.5.1 `TTFont` 的
    `ToUnicode` CMap 生成实现（仅准确映射 BMP 平面 U+0000–U+FFFF）。
    """
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    project_fonts = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "assets",
        "fonts",
    )
    font_candidates = [
        ("LXGWNeoXiHeiPlus", os.path.join(project_fonts, "LXGWNeoXiHeiPlus.ttf")),
        ("CJK_OFL", os.path.join(project_fonts, "NotoSansSC-Regular.ttf")),
        ("CJK_OFL", os.path.join(project_fonts, "NotoSansSC-Regular.otf")),
        ("CJK_OFL", os.path.join(project_fonts, "SourceHanSansSC-Regular.otf")),
        ("CJK_OFL", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ("CJK_OFL", "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        ("CJK_OFL", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ("CJK_OFL", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    ]
    registered = set(pdfmetrics.getRegisteredFontNames())
    for reg_name, fp in font_candidates:
        if os.path.exists(fp):
            try:
                if reg_name not in registered:
                    pdfmetrics.registerFont(TTFont(reg_name, fp))
                return reg_name
            except Exception:
                continue

    try:
        if "STSong-Light" not in registered:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        return "STSong-Light"
    except Exception:
        return "Helvetica"


# 保留内部下划线别名以兼容历史调用
_resolve_commercial_safe_cjk_font = resolve_commercial_safe_cjk_font


def build_pdf(filepath, title, data, headers, row_fn, header_bg="#C8102E"):
    """通用横向 A4 表格 PDF 导出工具（基于 ReportLab + 随仓开源中文字体）。

    Args:
        filepath: 输出 PDF 文件的绝对或相对路径。
        title: 报表顶部主标题文本。
        data: 原始数据记录列表。
        headers: 表头列名列表。
        row_fn: 行转换回调函数，接收单条 data 记录并返回与表头等长的字符串列表。
        header_bg: 表头背景色十六进制值，默认使用系统主题正红 `#C8102E`。
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_name = resolve_commercial_safe_cjk_font()

    doc = SimpleDocTemplate(
        filepath,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("title", parent=styles["Title"], fontName=font_name, fontSize=16)
    elements = [
        Paragraph(title, title_style),
        Spacer(1, 5 * mm),
    ]
    table_data = [headers]
    for item in data:
        table_data.append(row_fn(item))
    col_width = (landscape(A4)[0] - 20 * mm) / max(len(headers), 1)
    table = Table(table_data, colWidths=[col_width] * len(headers), repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font_name),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(header_bg)),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E5E7EB")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    elements.append(table)
    doc.build(elements)
