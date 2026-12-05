"""混合检索财务知识库服务（Hybrid RAG）— CJK BM25 + 长文档按页切片 + 可选 Embedding 融合。

设计借鉴 PaddleOCR `PP-ChatOCRv4` 的向量索引与长文档分块思路（`min_characters=3500`、
`block_size=300`、`overlap=50`）：
1. 100% 离线零依赖 CJK 分词（中文双字/三字词元 + 会计科目数字 + 英文词元）与标准 Okapi BM25 检索；
2. 配置 `NIVO_EMBEDDING_API_KEY`（或 `NIVO_EMBEDDING_ENABLED=1`）时自动启用外部 Embedding 余弦相似度加权融合；
3. 支持按账套严格隔离导入企业自定义制度、合同、税务 PDF/Markdown/TXT（自动经 `doc_to_markdown` 保留页码锚点）；
4. 全部检索结果强制返回精确页码溯源引用 `[来源: 文档名 · 第N页]`、相关性得分与摘要片段。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ── 默认存储路径（支持 NIVO_KB_DIR 覆盖以便单元测试完全隔离） ──
KB_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "knowledge"
KB_FILE = KB_DIR / "knowledge_base.json"

# ── PP-ChatOCRv4 风格长文档分块参数 ──
DEFAULT_MIN_CHARACTERS = 3500
DEFAULT_BLOCK_SIZE = 300
DEFAULT_OVERLAP = 50

_EMBED_LOCK = threading.RLock()
_EMBED_CACHE: dict[str, list[float]] = {}

# ── 内置核心财税知识库（30 条权威中国会计准则与税法实操） ──
BUILTIN_KNOWLEDGE = [
    {"id": "acc_001", "category": "会计基础", "title": "借贷记账法", "page": 1, "content": "借贷记账法是会计的基本记账规则。'借'表示资产增加、负债减少；'贷'表示资产减少、负债增加。每笔业务都要有借有贷，借贷必相等。资产类、费用类科目借方增加、贷方减少；负债类、权益类、收入类科目贷方增加、借方减少。", "keywords": ["借贷", "记账", "分录", "会计基础"]},
    {"id": "acc_002", "category": "会计基础", "title": "会计恒等式", "page": 1, "content": "资产 = 负债 + 所有者权益。这是整个会计体系的基础，资产负债表的编制依据。任何经济业务都不会破坏这个等式。", "keywords": ["恒等式", "资产", "负债", "权益", "平衡"]},
    {"id": "acc_003", "category": "会计基础", "title": "会计要素", "page": 1, "content": "会计要素分为六类：资产（企业拥有或控制的资源）、负债（企业承担的现时义务）、所有者权益（资产扣除负债后的剩余权益）、收入（日常活动导致的权益增加）、费用（日常活动导致的权益减少）、利润（收入减费用的净额）。", "keywords": ["要素", "资产", "负债", "权益", "收入", "费用", "利润"]},
    {"id": "acc_004", "category": "会计基础", "title": "会计科目分类", "page": 1, "content": "会计科目按性质分为五大类：(1)资产类（1001-1999）：库存现金、银行存款、应收账款、固定资产等；(2)负债类（2000-2999）：短期借款、应付账款、应交税费等；(3)权益类（3000-3999）：实收资本、资本公积、盈余公积、未分配利润；(4)成本类（4000-4999）：生产成本、制造费用；(5)损益类（5000-6999）：主营业务收入、管理费用、财务费用等。", "keywords": ["科目", "分类", "编码", "资产类", "负债类"]},
    {"id": "acc_005", "category": "会计基础", "title": "会计凭证", "page": 1, "content": "凭证分为原始凭证和记账凭证。原始凭证是经济业务发生时取得的原始证明（发票、收据、银行回单等）。记账凭证是会计人员根据原始凭证编制的、用于登记账簿的凭证，包含会计分录。凭证是审计和查账的重要依据。", "keywords": ["凭证", "原始凭证", "记账凭证", "发票"]},
    {"id": "acc_006", "category": "会计基础", "title": "权责发生制", "page": 1, "content": "权责发生制是企业会计确认的基础。收入在实现时确认（而非收到现金时），费用在发生时确认（而非支付现金时）。例如：12月提供服务但1月才收款，收入应确认在12月。行政事业单位一般采用收付实现制。", "keywords": ["权责发生制", "收付实现制", "确认", "收入确认"]},
    {"id": "rpt_001", "category": "财务报表", "title": "资产负债表", "page": 1, "content": "资产负债表反映企业在某一时点的财务状况，遵循'资产=负债+所有者权益'的会计恒等式。左方列示资产（流动资产+非流动资产），右方列示负债（流动负债+非流动负债）和所有者权益。编制依据是总账科目余额。", "keywords": ["资产负债表", "财务状况", "资产", "负债"]},
    {"id": "rpt_002", "category": "财务报表", "title": "利润表", "page": 1, "content": "利润表反映企业在一定期间的经营成果。核心公式：营业利润=营业收入-营业成本-税金及附加-期间费用+投资收益等；利润总额=营业利润+营业外收入-营业外支出；净利润=利润总额-所得税费用。编制依据是损益类科目发生额。", "keywords": ["利润表", "损益表", "收入", "费用", "净利润"]},
    {"id": "rpt_003", "category": "财务报表", "title": "现金流量表", "page": 1, "content": "现金流量表反映企业现金和现金等价物的流入和流出。分为三类：(1)经营活动：销售商品、支付工资等；(2)投资活动：购建固定资产、投资等；(3)筹资活动：借款、分配利润等。有助于评估企业支付能力和资金周转情况。", "keywords": ["现金流量表", "现金流", "经营", "投资", "筹资"]},
    {"id": "rpt_004", "category": "财务报表", "title": "试算平衡表", "page": 1, "content": "试算平衡表用于检查借贷是否平衡。全部科目的借方发生额合计应等于贷方发生额合计；全部科目的借方余额合计应等于贷方余额合计。试算平衡不能发现所有错误（如重记、漏记、借贷方向反了但金额相等）。", "keywords": ["试算平衡", "平衡", "检查", "核对"]},
    {"id": "tax_001", "category": "税务知识", "title": "增值税", "page": 1, "content": "增值税是对商品和服务在流转过程中增值部分征收的税。一般纳税人税率：13%（销售货物、加工修理）、9%（交通运输、建筑、农产品）、6%（现代服务、金融服务）。小规模纳税人征收率3%（减按1%优惠政策延续执行）。应纳税额=销项税额-进项税额。", "keywords": ["增值税", "税率", "进项", "销项", "一般纳税人", "小规模"]},
    {"id": "tax_002", "category": "税务知识", "title": "企业所得税", "page": 1, "content": "企业所得税对企业利润征收。基本税率25%。小微企业年应纳税所得额≤300万部分实际税率5%。高新技术企业15%。研发费用加计扣除100%。应纳税所得额=收入总额-不征税收入-免税收入-扣除-以前年度亏损。", "keywords": ["所得税", "企业所得税", "税率", "小微企业", "高新技术", "研发费用加计扣除"]},
    {"id": "tax_003", "category": "税务知识", "title": "个人所得税", "page": 1, "content": "个人所得税对个人所得征收。综合所得（工资薪金、劳务报酬、稿酬、特许权使用费）适用3%-45%七级超额累进税率。起征点5000元/月。专项附加扣除包括：子女教育、继续教育、大病医疗、住房贷款利息、住房租金、赡养老人、3岁以下婴幼儿照护。", "keywords": ["个人所得税", "个税", "工资", "专项扣除", "起征点"]},
    {"id": "tax_004", "category": "税务知识", "title": "附加税费", "page": 1, "content": "附加税费以实际缴纳的增值税、消费税为计税依据。包括：城市维护建设税（市区7%、县城5%、其他1%）、教育费附加3%、地方教育附加2%。小微企业可享受六税两费减半征收优惠。", "keywords": ["附加税", "城建税", "教育费附加", "城维税", "六税两费"]},
    {"id": "tax_005", "category": "税务知识", "title": "印花税", "page": 1, "content": "印花税对经济活动和经济交往中书立、使用的应税凭证征收。常见税目：买卖合同价款万分之三、借款合同万分之零点五、租赁合同千分之一、营业账簿万分之二点五。", "keywords": ["印花税", "合同", "凭证"]},
    {"id": "fa_001", "category": "固定资产", "title": "固定资产折旧", "page": 1, "content": "固定资产折旧是将固定资产成本在其使用寿命内系统分摊。方法：(1)直线法（年限平均法）：月折旧额=(原值-残值)/使用月数；(2)双倍余额递减法：年折旧率=2/使用年限；(3)年数总和法。当月增加当月不提，当月减少当月仍提。", "keywords": ["折旧", "固定资产", "直线法", "加速折旧"]},
    {"id": "fa_002", "category": "固定资产", "title": "固定资产入账标准", "page": 1, "content": "固定资产确认条件：(1)为生产商品、提供劳务、出租或经营管理而持有；(2)使用寿命超过一个会计年度。单价500万元以下的设备器具可一次性税前扣除。固定资产按历史成本计量。", "keywords": ["固定资产", "入账", "确认", "标准", "一次性税前扣除"]},
    {"id": "period_001", "category": "期末处理", "title": "期末结转", "page": 1, "content": "期末结转是将损益类科目余额转入'本年利润'科目。收入类结转：借：主营业务收入等，贷：本年利润。费用类结转：借：本年利润，贷：主营业务成本/管理费用等。结转后损益类科目余额为零。", "keywords": ["结转", "期末", "损益", "本年利润"]},
    {"id": "period_002", "category": "期末处理", "title": "期末结账流程", "page": 1, "content": "期末结账步骤：(1)检查本期所有凭证是否已审核过账；(2)计提折旧、摊销；(3)计提工资、社保；(4)结转制造费用到生产成本；(5)结转完工产品到库存商品；(6)结转销售成本；(7)结转损益到本年利润；(8)计提所得税；(9)结账锁定期间。", "keywords": ["结账", "流程", "期末", "步骤"]},
    {"id": "entry_001", "category": "常见分录", "title": "收到投资款", "page": 1, "content": "借：银行存款  贷：实收资本（按投资份额）  贷：资本公积-资本溢价（如有溢价）。注意：需按投资人设置明细科目。", "keywords": ["投资", "实收资本", "股东"]},
    {"id": "entry_002", "category": "常见分录", "title": "采购原材料", "page": 1, "content": "借：原材料  借：应交税费-应交增值税(进项税额)  贷：银行存款/应付账款。如果取得增值税专用发票，进项税额可以抵扣。", "keywords": ["采购", "原材料", "进项", "采购入库"]},
    {"id": "entry_003", "category": "常见分录", "title": "销售商品", "page": 1, "content": "借：银行存款/应收账款  贷：主营业务收入  贷：应交税费-应交增值税(销项税额)。同时结转成本：借：主营业务成本  贷：库存商品。", "keywords": ["销售", "收入", "销项", "结转成本"]},
    {"id": "entry_004", "category": "常见分录", "title": "发放工资", "page": 1, "content": "计提时：借：管理费用/销售费用/生产成本  贷：应付职工薪酬。发放时：借：应付职工薪酬  贷：银行存款  贷：应交税费-应交个人所得税（代扣代缴）  贷：其他应付款-社保/公积金（个人部分）。", "keywords": ["工资", "薪酬", "发放", "计提"]},
    {"id": "entry_005", "category": "常见分录", "title": "报销费用", "page": 1, "content": "借：管理费用-XX费  借：应交税费-应交增值税(进项税额)（如有专票）  贷：银行存款/库存现金。常见明细：办公费、差旅费、交通费、招待费、通讯费等。", "keywords": ["报销", "费用", "管理费用", "差旅费"]},
    {"id": "entry_006", "category": "常见分录", "title": "缴纳社保", "page": 1, "content": "借：应付职工薪酬-社保（单位部分）  借：其他应付款-社保（个人部分）  贷：银行存款。社保包括养老、医疗、失业、工伤保险及住房公积金。", "keywords": ["社保", "五险一金", "养老保险", "医疗保险"]},
    {"id": "entry_007", "category": "常见分录", "title": "计提折旧", "page": 1, "content": "借：管理费用-折旧费/制造费用-折旧费/销售费用-折旧费  贷：累计折旧。按固定资产使用部门计入不同费用科目。", "keywords": ["折旧", "计提折旧", "累计折旧"]},
    {"id": "analysis_001", "category": "财务分析", "title": "流动比率", "page": 1, "content": "流动比率=流动资产/流动负债。反映企业短期偿债能力。一般认为2:1较合适，但不同行业标准不同。", "keywords": ["流动比率", "偿债能力", "短期", "流动性"]},
    {"id": "analysis_002", "category": "财务分析", "title": "资产负债率", "page": 1, "content": "资产负债率=负债总额/资产总额×100%。反映企业长期偿债能力和财务风险。一般40%-60%较合理，超过70%需警惕偿债风险。", "keywords": ["资产负债率", "负债率", "杠杆", "风险"]},
    {"id": "analysis_003", "category": "财务分析", "title": "毛利率与净利率", "page": 1, "content": "毛利率=(营业收入-营业成本)/营业收入×100%，反映产品盈利能力。净利率=净利润/营业收入×100%，反映综合盈利能力。", "keywords": ["毛利率", "净利率", "利润率", "盈利能力"]},
    {"id": "analysis_004", "category": "财务分析", "title": "应收账款周转率", "page": 1, "content": "应收账款周转率=营业收入/平均应收账款余额。周转率越高说明回款效率越高，应收账款周转天数=365/周转率。", "keywords": ["应收账款", "周转率", "回款", "周转天数"]},
]


def _resolve_kb_dir() -> Path:
    """解析知识库持久化根目录（优先尊重 NIVO_KB_DIR 环境变量实现测试隔离）。"""
    env_dir = (os.getenv("NIVO_KB_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    return KB_DIR


def _ensure_dir() -> Path:
    """确保知识库存储目录存在并返回路径对象。"""
    root = _resolve_kb_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _global_kb_file() -> Path:
    """返回全局自定义知识库 JSON 文件路径。"""
    return _resolve_kb_dir() / "knowledge_base.json"


def _ledger_kb_file(ledger_id: int) -> Path:
    """返回指定账套严格隔离的知识库文档切片 JSON 文件路径。"""
    return _resolve_kb_dir() / f"ledger_{int(ledger_id)}_kb.json"


def _load_json_list(path: Path) -> list[dict]:
    """安全读取 JSON 列表文件，不存在或损坏时返回空列表。"""
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def _save_json_list(path: Path, entries: list[dict]) -> None:
    """将知识库条目列表以 UTF-8 美化 JSON 落盘保存。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_custom(ledger_id: Optional[int] = None) -> list[dict]:
    """加载全局自定义知识条目及指定账套专属导入的文档切片。"""
    out = _load_json_list(_global_kb_file())
    if ledger_id is not None:
        out = out + _load_json_list(_ledger_kb_file(int(ledger_id)))
    return out


def _save_custom(entries: list[dict], ledger_id: Optional[int] = None) -> None:
    """持久化全局或指定账套专属的知识条目。"""
    _ensure_dir()
    target = _ledger_kb_file(int(ledger_id)) if ledger_id is not None else _global_kb_file()
    _save_json_list(target, entries)


def _tokenize_cjk(text_val: str) -> list[str]:
    """零依赖 CJK + 英文/数字混合分词器（中文单字+双字+三字词元，适配财税专有名词 BM25 检索）。"""
    raw = str(text_val or "").strip().lower()
    if not raw:
        return []
    tokens: list[str] = []
    # 英文单词与会计科目/税率数字
    for word in re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", raw):
        tokens.append(word)
    # 连续汉字提取 2-gram 与 3-gram（兼顾短词与复合财税术语），短于 2 字保留单字
    for seg in re.findall(r"[\u4e00-\u9fff]+", raw):
        n = len(seg)
        if n == 1:
            tokens.append(seg)
        else:
            for i in range(n - 1):
                tokens.append(seg[i : i + 2])
            for i in range(n - 2):
                tokens.append(seg[i : i + 3])
            if 2 <= n <= 8:
                tokens.append(seg)
    return tokens


def chunk_markdown_document(
    markdown_text: str,
    *,
    title: str,
    category: str = "企业制度",
    doc_id: Optional[str] = None,
    min_characters: int = DEFAULT_MIN_CHARACTERS,
    block_size: int = DEFAULT_BLOCK_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    force_chunk: bool = False,
) -> list[dict]:
    """借鉴 PP-ChatOCRv4 按页码锚点 `<!-- page: N -->` 与滑窗参数对文档执行可溯源切片。

    当文档总长度超过 `min_characters`（默认 3500）、或单页超过 `block_size * 2`、或显式指定
    `force_chunk=True` 时，按 `block_size=300`、`overlap=50` 滑窗切片并保留每片的准确页码 `page`。
    """
    raw = str(markdown_text or "").strip()
    if not raw:
        return []

    # 1) 按 `<!-- page: N -->` 拆分为逐页内容
    page_re = re.compile(r"<!--\s*page\s*:\s*(\d+)\s*-->", re.IGNORECASE)
    matches = list(page_re.finditer(raw))
    pages: list[tuple[int, str]] = []
    if matches:
        for idx, m in enumerate(matches):
            pno = int(m.group(1))
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
            body = raw[start:end].strip()
            if body:
                pages.append((pno, body))
    else:
        pages.append((1, raw))

    total_chars = sum(len(body) for _, body in pages)
    need_window = bool(force_chunk or total_chars > int(min_characters))
    bsize = max(100, int(block_size))
    ovlp = max(0, min(bsize // 2, int(overlap)))
    step = max(1, bsize - ovlp)
    base_doc_id = doc_id or f"doc_{hashlib.sha1(f'{title}:{raw[:200]}'.encode('utf-8')).hexdigest()[:10]}"

    chunks: list[dict] = []
    c_idx = 0
    for pno, body in pages:
        if not need_window and len(body) <= bsize * 2:
            c_idx += 1
            chunks.append({
                "id": f"{base_doc_id}_p{pno}_c{c_idx}",
                "doc_id": base_doc_id,
                "category": category,
                "title": title,
                "page": pno,
                "content": body,
                "keywords": [title, category],
                "source_type": "document",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            continue

        # 滑窗切片（尽量在段落/句号边界收尾，避免硬截断汉字数字）
        pos = 0
        blen = len(body)
        while pos < blen:
            end = min(blen, pos + bsize)
            if end < blen:
                # 在窗口末尾 40 字内寻找自然断句符
                soft = body[max(pos + bsize // 2, end - 40) : end]
                for sep in ("\n\n", "\n", "。", "；", "！", "？"):
                    rpos = soft.rfind(sep)
                    if rpos != -1:
                        end = max(pos + bsize // 2, end - 40) + rpos + len(sep)
                        break
            piece = body[pos:end].strip()
            if piece:
                c_idx += 1
                chunks.append({
                    "id": f"{base_doc_id}_p{pno}_c{c_idx}",
                    "doc_id": base_doc_id,
                    "category": category,
                    "title": title,
                    "page": pno,
                    "content": piece,
                    "keywords": [title, category],
                    "source_type": "document",
                    "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })
            if end >= blen:
                break
            pos = max(pos + 1, end - ovlp)
            if pos >= blen or (blen - pos) < ovlp // 2:
                if end < blen:
                    pos = end
                else:
                    break
    return chunks


def _get_embedding_vector(text_val: str) -> Optional[list[float]]:
    """可选调用外部 OpenAI 兼容 Embedding 接口并按 SHA-256 内存缓存（未配置时零阻塞返回 None）。"""
    enabled = (os.getenv("NIVO_EMBEDDING_ENABLED") or "").strip().lower() in ("1", "true", "yes")
    api_key = (os.getenv("NIVO_EMBEDDING_API_KEY") or (os.getenv("OPENAI_API_KEY") if enabled else "") or "").strip()
    if not api_key:
        return None
    snippet = str(text_val or "").strip()[:1500]
    if not snippet:
        return None
    key_hash = hashlib.sha256(snippet.encode("utf-8")).hexdigest()
    with _EMBED_LOCK:
        if key_hash in _EMBED_CACHE:
            return _EMBED_CACHE[key_hash]

    base_url = (os.getenv("NIVO_EMBEDDING_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip().rstrip("/")
    model = (os.getenv("NIVO_EMBEDDING_MODEL") or "text-embedding-3-small").strip()
    endpoint = base_url if base_url.endswith("/embeddings") else f"{base_url}/embeddings"
    body = json.dumps({"model": model, "input": snippet}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        vec = data["data"][0]["embedding"]
        if isinstance(vec, list) and vec:
            vec_f = [float(x) for x in vec]
            with _EMBED_LOCK:
                if len(_EMBED_CACHE) > 2000:
                    _EMBED_CACHE.clear()
                _EMBED_CACHE[key_hash] = vec_f
            return vec_f
    except Exception as exc:
        logger.debug("外部 Embedding 检索回退纯 BM25: %s", exc)
    return None


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """计算两个等长稠密向量的余弦相似度。"""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(0.0, dot / (na * nb))


def get_all(ledger_id: Optional[int] = None) -> list[dict]:
    """获取全部可用知识条目（内置 30 条 + 全局自定义 + 指定账套专属文档切片）。"""
    return BUILTIN_KNOWLEDGE + _load_custom(ledger_id=ledger_id)


def search(
    query: str,
    limit: int = 5,
    *,
    ledger_id: Optional[int] = None,
    category: Optional[str] = None,
) -> list[dict]:
    """执行 Hybrid RAG 混合检索（CJK Okapi BM25 + 可选 Embedding 融合），强制返回页码溯源引用。"""
    q_raw = str(query or "").strip()
    if not q_raw:
        return []
    q_lower = q_raw.lower()
    q_tokens = _tokenize_cjk(q_raw)
    if not q_tokens:
        return []

    corpus = get_all(ledger_id=ledger_id)
    if category:
        corpus = [e for e in corpus if e.get("category") == category]
    if not corpus:
        return []

    # 1) 语料 CJK 分词与 Okapi BM25 词频/逆文档频率计算
    docs_tokens: list[list[str]] = []
    doc_freq: Counter = Counter()
    for entry in corpus:
        blob = " ".join([
            str(entry.get("title") or ""),
            str(entry.get("title") or ""),  # 标题双倍权重
            " ".join(str(k) for k in (entry.get("keywords") or [])),
            str(entry.get("content") or ""),
        ])
        toks = _tokenize_cjk(blob)
        docs_tokens.append(toks)
        for tk in set(toks):
            doc_freq[tk] += 1

    n_docs = len(corpus)
    avgdl = sum(len(t) for t in docs_tokens) / float(max(1, n_docs))
    k1 = 1.5
    b = 0.75
    q_unique = list(dict.fromkeys(q_tokens))

    bm25_scores: list[tuple[float, int]] = []
    for idx, (entry, toks) in enumerate(zip(corpus, docs_tokens)):
        tf_map = Counter(toks)
        dl = max(1, len(toks))
        score = 0.0
        for qt in q_unique:
            tf = tf_map.get(qt, 0)
            if tf <= 0:
                continue
            df = doc_freq.get(qt, 0)
            idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            score += idf * ((tf * (k1 + 1.0)) / denom)

        # 精确子串与标题命中加权
        title_l = str(entry.get("title") or "").lower()
        content_l = str(entry.get("content") or "").lower()
        if q_lower == title_l:
            score += 8.0
        elif q_lower in title_l:
            score += 3.5
        elif q_lower in content_l:
            score += 2.0

        if score > 0.0:
            bm25_scores.append((score, idx))

    if not bm25_scores:
        return []

    bm25_scores.sort(key=lambda pair: pair[0], reverse=True)
    # 2) 若配置了外部 Embedding，对 Top-15 候选做向量余弦相似度融合重排
    top_candidates = bm25_scores[: max(int(limit) * 3, 15)]
    max_bm25 = max(sc for sc, _ in top_candidates) or 1.0
    q_vec = _get_embedding_vector(q_raw)

    ranked: list[tuple[float, dict]] = []
    for raw_bm25, idx in top_candidates:
        entry = corpus[idx]
        norm_bm25 = raw_bm25 / max_bm25
        final_score = raw_bm25
        if q_vec is not None:
            d_vec = _get_embedding_vector(f"{entry.get('title', '')}\n{entry.get('content', '')}")
            if d_vec is not None:
                cos_sim = _cosine_similarity(q_vec, d_vec)
                final_score = (0.65 * norm_bm25 + 0.35 * cos_sim) * max_bm25

        page_no = int(entry.get("page") or 1)
        title_str = str(entry.get("title") or "财税知识")
        content_str = str(entry.get("content") or "")
        citation = f"[来源: {title_str} · 第{page_no}页]"
        enriched = {
            **entry,
            "page": page_no,
            "score": round(final_score, 4),
            "citation": citation,
            "snippet": content_str[:220] + ("..." if len(content_str) > 220 else ""),
            "source_type": str(entry.get("source_type") or ("document" if entry.get("doc_id") else "builtin")),
        }
        ranked.append((final_score, enriched))

    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in ranked[: max(1, int(limit))]]


def import_document(
    filename: str,
    content: bytes,
    *,
    ledger_id: Optional[int] = None,
    category: str = "企业制度",
    title: Optional[str] = None,
    min_characters: int = DEFAULT_MIN_CHARACTERS,
    block_size: int = DEFAULT_BLOCK_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    force_chunk: bool = False,
) -> dict:
    """导入自定义 PDF/Markdown/TXT/图片文档，自动转 Markdown、按页切片并持久化至账套隔离知识库。"""
    from app.services.ocr_engine import doc_to_markdown

    fname = os.path.basename(str(filename or "custom_doc.txt"))
    doc_title = (title or Path(fname).stem or fname).strip()
    md_res = doc_to_markdown(fname, content)
    doc_id = f"doc_{hashlib.sha1(f'{ledger_id}:{fname}:{len(content)}'.encode('utf-8')).hexdigest()[:10]}"

    chunks = chunk_markdown_document(
        md_res["markdown"],
        title=doc_title,
        category=category,
        doc_id=doc_id,
        min_characters=min_characters,
        block_size=block_size,
        overlap=overlap,
        force_chunk=force_chunk,
    )
    if not chunks:
        raise ValueError("未能从上传文档中提取有效文本内容，请确认文件非空白")

    existing = _load_json_list(_ledger_kb_file(int(ledger_id)) if ledger_id is not None else _global_kb_file())
    # 覆盖同 doc_id 旧切片保证幂等
    filtered = [e for e in existing if e.get("doc_id") != doc_id]
    filtered.extend(chunks)
    _save_custom(filtered, ledger_id=ledger_id)

    return {
        "doc_id": doc_id,
        "filename": fname,
        "title": doc_title,
        "category": category,
        "ledger_id": ledger_id,
        "page_count": md_res["page_count"],
        "chunk_count": len(chunks),
        "doc_type": md_res["doc_type"],
        "has_seal": md_res["has_seal"],
        "confidence": md_res["confidence"],
    }


def list_documents(ledger_id: Optional[int] = None) -> list[dict]:
    """列出指定账套已导入的自定义知识库文档汇总清单（按 doc_id 聚合页数与切片数）。"""
    entries = _load_json_list(_ledger_kb_file(int(ledger_id))) if ledger_id is not None else _load_json_list(_global_kb_file())
    grouped: dict[str, dict] = {}
    for e in entries:
        did = str(e.get("doc_id") or e.get("id") or "")
        if not did:
            continue
        if did not in grouped:
            grouped[did] = {
                "doc_id": did,
                "title": str(e.get("title") or did),
                "category": str(e.get("category") or "企业制度"),
                "chunk_count": 0,
                "max_page": 1,
                "created_at": str(e.get("created_at") or ""),
            }
        grouped[did]["chunk_count"] += 1
        grouped[did]["max_page"] = max(grouped[did]["max_page"], int(e.get("page") or 1))
    return list(grouped.values())


def delete_document(doc_id: str, ledger_id: Optional[int] = None) -> int:
    """按文档 ID 删除指定账套知识库中的全部切片，返回删除切片数量。"""
    target_file = _ledger_kb_file(int(ledger_id)) if ledger_id is not None else _global_kb_file()
    entries = _load_json_list(target_file)
    kept = [e for e in entries if e.get("doc_id") != doc_id and e.get("id") != doc_id]
    removed = len(entries) - len(kept)
    if removed > 0:
        _save_json_list(target_file, kept)
    return removed


def get_categories(ledger_id: Optional[int] = None) -> list[str]:
    """获取当前可见知识库的全部分类标签列表。"""
    cats: list[str] = []
    seen: set[str] = set()
    for entry in get_all(ledger_id=ledger_id):
        cat = str(entry.get("category") or "")
        if cat and cat not in seen:
            cats.append(cat)
            seen.add(cat)
    return cats


def get_by_category(category: str, ledger_id: Optional[int] = None) -> list[dict]:
    """按分类筛选获取知识条目列表。"""
    return [e for e in get_all(ledger_id=ledger_id) if e.get("category") == category]


def add_custom(
    title: str,
    content: str,
    category: str = "自定义",
    keywords: Optional[list[str]] = None,
    *,
    ledger_id: Optional[int] = None,
    page: int = 1,
) -> dict:
    """添加单条自定义财税知识条目并持久化保存。"""
    target_file = _ledger_kb_file(int(ledger_id)) if ledger_id is not None else _global_kb_file()
    entries = _load_json_list(target_file)
    entry = {
        "id": f"custom_{len(entries) + 1:03d}",
        "doc_id": f"custom_{len(entries) + 1:03d}",
        "category": category,
        "title": title,
        "page": int(page),
        "content": content,
        "keywords": keywords or [title],
        "source_type": "custom",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    entries.append(entry)
    _save_custom(entries, ledger_id=ledger_id)
    return entry


def get_context_for_llm(query: str, limit: int = 3, *, ledger_id: Optional[int] = None) -> str:
    """检索与用户提问最相关的知识切片并格式化为带 `[来源: 文档名 · 第N页]` 溯源的 LLM 上下文。"""
    results = search(query, limit=limit, ledger_id=ledger_id)
    if not results:
        return ""
    lines = ["以下是混合知识库检索到的参考资料（回答时请附带引用标注）：", ""]
    for item in results:
        lines.append(f"- {item['citation']} **{item['title']}**：{item['content']}")
    return "\n".join(lines)
