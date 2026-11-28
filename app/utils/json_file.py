"""JSON 文件读写工具"""
import json


def read_json(filepath, encoding="utf-8"):
    """读取 JSON 文件并返回解析后的数据

    Args:
        filepath: JSON 文件路径（str 或 Path）
        encoding: 文件编码，默认 utf-8

    Returns:
        解析后的 Python 对象（dict / list / 标量等）

    Raises:
        FileNotFoundError: 文件不存在
        json.JSONDecodeError: 文件内容不是合法 JSON（错误信息中附带文件路径）
        UnicodeDecodeError: 文件编码与指定 encoding 不匹配
    """
    try:
        with open(filepath, "r", encoding=encoding) as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise json.JSONDecodeError(f"{e.msg} (文件: {filepath})", e.doc, e.pos) from e
    except UnicodeDecodeError as e:
        raise UnicodeDecodeError(e.encoding, e.object, e.start, e.end, f"文件编码与 {encoding} 不符 (文件: {filepath})") from e


def read_json_dict(filepath):
    """读取 JSON 文件并返回 dict（根节点必须是对象，否则抛 ValueError）

    适用于账套备份等以对象为根节点的结构化数据。
    """
    data = read_json(filepath)
    if not isinstance(data, dict):
        raise ValueError(f"JSON 根节点必须是对象(dict)，实际为 {type(data).__name__}: {filepath}")
    return data
