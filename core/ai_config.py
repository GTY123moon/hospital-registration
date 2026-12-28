"""AI 接入配置层：统一读取、校验与连通性自检。

定位：平台里所有「AI 配置」相关的事情都走这里，业务模块不再各自读环境变量。
业务请求仍由 ``core.ai_provider.chat_completion`` 发出，本模块只负责「配置从哪来、
配齐没有、连不连得通」，保证全平台只有一条出网路径。

配置来源优先级（高 → 低）：
    1. Django ``settings`` 的 AI_* 字段（组长若在 settings.py 显式配置，以它为准）
    2. 环境变量 AI_*（兼容迁移期的 ARK_* 别名）
    3. ``medical_platform/local_settings.py`` 的同名属性（本机私有，不进 Git）
    4. 本文件的 DEFAULT_CONFIG 默认值

对外接口：
    get_config()      完整配置字典（含平台名、是否配齐）
    is_configured()   Key 与模型是否配齐
    missing_fields()  缺哪几项，便于页面提示与日志留痕
    health()          不联网的配置快照（脱敏 Key、平台、模型、缺失项）
    ping()            真实发一次最小请求，返回 ok / 原因 / 延迟，用于配好 Key 后自检
    mask_key()        Key 脱敏显示

典型用法：
    from core.ai_config import health, ping
    print(health()['configured'])
    print(ping()['detail'])
"""

import json
import os
import time
import urllib.error
import urllib.request

# 默认值：默认按硅基流动的 OpenAI 兼容地址与 Qwen 小模型，课设够用且便宜
DEFAULT_CONFIG = {
    'AI_BASE_URL': 'https://api.siliconflow.cn/v1/chat/completions',
    'AI_API_KEY': '',
    'AI_MODEL': 'Qwen/Qwen2.5-7B-Instruct',
    'AI_TIMEOUT': 20,
    'AI_TEMPERATURE': 0.2,
    'AI_MAX_TOKENS': 700,
}

# 旧方舟配置别名，方便从火山方舟平滑迁移到其他平台
ALIASES = {
    'AI_BASE_URL': ('ARK_BASE_URL',),
    'AI_API_KEY': ('ARK_API_KEY',),
    'AI_MODEL': ('ARK_MODEL',),
}


# ---------------------------------------------------------------------
# 配置读取
# ---------------------------------------------------------------------
def _from_settings(name):
    """取 Django settings 中的同名字段；未配置或 settings 不可用时返回 None。"""
    try:
        from django.conf import settings
    except Exception:
        return None
    if not getattr(settings, 'configured', False):
        return None
    value = getattr(settings, name, None)
    return value or None


def _from_local_settings(name):
    """取 local_settings.py（不进 Git 的本机私有配置）中的同名属性。"""
    try:
        from medical_platform import local_settings
    except ImportError:
        return None
    value = getattr(local_settings, name, None)
    return value or None


def _raw(name):
    """按优先级取原始值，全空时回退默认值。"""
    candidates = [_from_settings(name), os.environ.get(name)]
    for alias in ALIASES.get(name, ()):
        candidates.append(os.environ.get(alias))
    for value in candidates:
        if value:
            return value
    for attr in (name,) + ALIASES.get(name, ()):
        value = _from_local_settings(attr)
        if value:
            return value
    return DEFAULT_CONFIG.get(name, '')


def _as_int(value, default):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _as_float(value, default):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def detect_provider(base_url):
    """按接口地址推断平台中文名，用于页面提示与结果留痕。"""
    base_url = (base_url or '').lower()
    if 'siliconflow' in base_url:
        return '硅基流动'
    if 'dashscope' in base_url:
        return '阿里百炼'
    if 'volces.com' in base_url:
        return '豆包方舟'
    if 'deepseek' in base_url:
        return 'DeepSeek'
    if 'openai' in base_url:
        return 'OpenAI'
    return '远程大模型'


def mask_key(api_key):
    """Key 脱敏：只露前 4 与后 4，短 Key 全掩，避免日志/截图泄露。"""
    if not api_key:
        return ''
    if len(api_key) <= 8:
        return '*' * len(api_key)
    return '%s****%s' % (api_key[:4], api_key[-4:])


def get_config():
    """返回完整配置字典。"""
    base_url = str(_raw('AI_BASE_URL') or DEFAULT_CONFIG['AI_BASE_URL']).strip()
    api_key = str(_raw('AI_API_KEY') or '').strip()
    model = str(_raw('AI_MODEL') or '').strip()
    return {
        'base_url': base_url,
        'api_key': api_key,
        'model': model,
        'timeout': _as_int(_raw('AI_TIMEOUT'), DEFAULT_CONFIG['AI_TIMEOUT']),
        'temperature': _as_float(_raw('AI_TEMPERATURE'), DEFAULT_CONFIG['AI_TEMPERATURE']),
        'max_tokens': _as_int(_raw('AI_MAX_TOKENS'), DEFAULT_CONFIG['AI_MAX_TOKENS']),
        'provider': detect_provider(base_url),
        'configured': bool(api_key and model),
    }


def is_configured():
    """Key 与模型是否配齐。"""
    return get_config()['configured']


def missing_fields():
    """返回缺失的配置项名称列表，空列表表示已配齐。"""
    cfg = get_config()
    missing = []
    if not cfg['api_key']:
        missing.append('AI_API_KEY')
    if not cfg['model']:
        missing.append('AI_MODEL')
    return missing


# ---------------------------------------------------------------------
# 配置快照（不联网）
# ---------------------------------------------------------------------
def health():
    """配置快照，供页面提示、日志与自检命令使用。"""
    cfg = get_config()
    missing = missing_fields()
    return {
        'configured': cfg['configured'],
        'provider': cfg['provider'],
        'base_url': cfg['base_url'],
        'model': cfg['model'],
        'key_masked': mask_key(cfg['api_key']),
        'timeout': cfg['timeout'],
        'temperature': cfg['temperature'],
        'max_tokens': cfg['max_tokens'],
        'missing': missing,
        'hint': (
            '配置已就绪，可用 ping() 或 manage.py ai_check --ping 验证连通性。'
            if cfg['configured']
            else '未配置 %s，AI 相关功能会自动降级到本地规则，不影响流程跑通。'
                 % '、'.join(missing)
        ),
    }


# ---------------------------------------------------------------------
# 连通性自检（联网）
# ---------------------------------------------------------------------
def _build_probe_payload(cfg):
    payload = {
        'model': cfg['model'],
        'messages': [
            {'role': 'system', 'content': '你是连通性探针，只回复两个字。'},
            {'role': 'user', 'content': '请回复：正常'},
        ],
        'temperature': 0,
        'max_tokens': 16,
    }
    # service_tier 是方舟专有字段，只在方舟域名附带，其他平台不发送
    if 'volces.com' in cfg['base_url']:
        payload['service_tier'] = 'fast'
    return payload


def ping(timeout=None):
    """发一次最小请求验证配置是否真的可用，返回诊断结果。

    返回 dict：
        ok         是否连通
        status     ok / unconfigured / auth / model / rate_limit / network / http / server
        detail     给人看的一句话原因
        latency_ms 耗时（毫秒），未发出请求时为 None
        reply      模型返回的原文（成功时）
    """
    cfg = get_config()
    if not cfg['configured']:
        return {
            'ok': False,
            'status': 'unconfigured',
            'latency_ms': None,
            'reply': '',
            'detail': '未配置 %s，先填 Key 再测试连通性。' % '、'.join(missing_fields()),
        }

    payload = _build_probe_payload(cfg)
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        cfg['base_url'], data=body,
        headers={'Authorization': 'Bearer %s' % cfg['api_key'],
                 'Content-Type': 'application/json'},
        method='POST')

    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout or cfg['timeout']) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        elapsed = int((time.monotonic() - started) * 1000)
        reply = data['choices'][0]['message']['content']
        return {
            'ok': True,
            'status': 'ok',
            'latency_ms': elapsed,
            'reply': (reply or '').strip()[:80],
            'detail': '%s 连通正常，%s 可用。' % (cfg['provider'], cfg['model']),
        }
    except urllib.error.HTTPError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        code = exc.code
        if code in (401, 403):
            status, detail = 'auth', '鉴权失败（HTTP %d）：Key 无效、过期或没有该模型权限。' % code
        elif code == 404:
            status, detail = 'model', '接口或模型不存在（HTTP 404）：检查 AI_BASE_URL 是否以 /chat/completions 结尾，以及 AI_MODEL 名称是否正确。'
        elif code == 429:
            status, detail = 'rate_limit', '触发限流或余额不足（HTTP 429）：稍后重试或换更小的模型。'
        elif 500 <= code < 600:
            status, detail = 'server', '平台侧异常（HTTP %d）：稍后重试或换平台。' % code
        else:
            status, detail = 'http', '请求被拒（HTTP %d）：%s' % (code, exc.reason)
        return {'ok': False, 'status': status, 'latency_ms': elapsed,
                'reply': '', 'detail': detail}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return {
            'ok': False,
            'status': 'network',
            'latency_ms': elapsed,
            'reply': '',
            'detail': '网络不可达或超时（%s）：检查本机网络/代理，或调大 AI_TIMEOUT。' % exc,
        }
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return {
            'ok': False,
            'status': 'format',
            'latency_ms': elapsed,
            'reply': '',
            'detail': '返回结构不符合 OpenAI 兼容格式（%s）：确认 AI_BASE_URL 指向 /chat/completions。' % exc,
        }
