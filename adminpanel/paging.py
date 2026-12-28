"""成员3 模块内部使用的列表分页与链接拼装工具。

只服务 adminpanel 的号源列表、预约单列表；不改动公共 views、不影响其他成员。
用法：
    page_obj = paginate(request, qs)
    page_obj = paginate(request, qs, page_size=15, size_choices=(15, 30, 50))
模板里 include 'adminpanel/_pager.html'。
"""

from django.core.paginator import Paginator

PAGE_SIZE = 30


def qs_with(request, **overrides):
    """在当前查询串基础上替换若干参数（值为 None 表示删除），丢掉 page。"""
    params = request.GET.copy()
    params.pop('page', None)
    for key, value in overrides.items():
        if value is None or value == '':
            params.pop(key, None)
        else:
            params[key] = value
    return params.urlencode()


def _resolve_page_size(request, default, size_choices):
    """读取 ?page_size=，非法或不在允许列表时回退默认值。"""
    if not size_choices:
        return default, ()
    try:
        wanted = int(request.GET.get('page_size', ''))
    except (TypeError, ValueError):
        wanted = default
    if wanted not in size_choices:
        wanted = default
    return wanted, tuple(size_choices)


def paginate(request, queryset, page_size=PAGE_SIZE, size_choices=None):
    """返回 Page 对象，并附加模板需要的页码窗口与「保留筛选条件」的查询串。

    page_obj.base_qs：去掉 page 后的完整查询串（含 page_size），供翻页链接使用。
    page_obj.size_links：[(条数, 去掉 page 并切换 page_size 后的查询串)]，供每页条数切换。
    """
    page_size, size_choices = _resolve_page_size(request, page_size, size_choices)
    paginator = Paginator(queryset, page_size)
    page_obj = paginator.get_page(request.GET.get('page'))

    params = request.GET.copy()
    params.pop('page', None)
    page_obj.base_qs = params.urlencode()
    page_obj.page_size = page_size

    size_links = []
    for size in size_choices:
        q = request.GET.copy()
        q.pop('page', None)
        q['page_size'] = str(size)
        size_links.append((size, q.urlencode(), size == page_size))
    page_obj.size_links = size_links

    number, total = page_obj.number, paginator.num_pages
    if total <= 7:
        links = list(range(1, total + 1))
    else:
        keep = {1, 2, number - 1, number, number + 1, total - 1, total}
        links, prev = [], None
        for n in sorted(n for n in keep if 1 <= n <= total):
            if prev is not None and n - prev > 1:
                links.append(None)          # 省略号
            links.append(n)
            prev = n
    page_obj.page_links = links
    return page_obj
