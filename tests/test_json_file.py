"""
JSON 文件读取工具测试 (app/utils/json_file.py)

运行方法: python tests/test_json_file.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.utils.json_file import read_json, read_json_dict


def _write_tmp(content, mode="w", encoding="utf-8"):
    """写入临时文件，返回路径（调用方负责删除）"""
    kwargs = {"mode": mode, "suffix": ".json", "delete": False}
    if "b" in mode:
        f = tempfile.NamedTemporaryFile(**kwargs)
    else:
        f = tempfile.NamedTemporaryFile(encoding=encoding, **kwargs)
    f.write(content)
    f.close()
    return f.name


def test_read_json_normal():
    """正常读取（含中文、嵌套 list）"""
    d = {"a": 1, "name": "中文", "list": [1, 2, 3]}
    path = _write_tmp(json.dumps(d, ensure_ascii=False))
    try:
        assert read_json(path) == d
        assert read_json_dict(path) == d
    finally:
        os.remove(path)


def test_read_json_not_exists():
    """文件不存在抛 FileNotFoundError"""
    try:
        read_json(os.path.join(tempfile.gettempdir(), "no_such_file_xyz.json"))
        raise AssertionError("应抛出 FileNotFoundError")
    except FileNotFoundError:
        pass


def test_read_json_invalid():
    """非法 JSON 抛 JSONDecodeError 且错误信息含文件路径"""
    path = _write_tmp("{bad json")
    try:
        try:
            read_json(path)
            raise AssertionError("应抛出 JSONDecodeError")
        except json.JSONDecodeError as e:
            assert path in str(e)
    finally:
        os.remove(path)


def test_read_json_encoding_error():
    """编码不符抛 UnicodeDecodeError"""
    path = _write_tmp("中文".encode("gbk"), mode="wb")
    try:
        try:
            read_json(path)
            raise AssertionError("应抛出 UnicodeDecodeError")
        except UnicodeDecodeError:
            pass
    finally:
        os.remove(path)


def test_read_json_dict_rejects_non_dict():
    """list 可被 read_json 读取，但 read_json_dict 抛 ValueError"""
    path = _write_tmp("[1, 2, 3]")
    try:
        assert read_json(path) == [1, 2, 3]
        try:
            read_json_dict(path)
            raise AssertionError("应抛出 ValueError")
        except ValueError:
            pass
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    ok = 0
    for fn in test_fns:
        try:
            fn()
            ok += 1
            print(f"  \u2705 {fn.__name__}")
        except Exception as e:
            print(f"  \u274c {fn.__name__}: {e}")
    print(f"\n\u7ed3\u679c: {ok} / {len(test_fns)} \u901a\u8fc7")
    sys.exit(0 if ok == len(test_fns) else 1)
