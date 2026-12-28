"""manage.py ai_check：检查 AI 接入配置，可选真实连通测试。

用法：
    python manage.py ai_check          只读配置（不联网，随时可跑）
    python manage.py ai_check --ping   额外发一次最小请求，验证 Key/模型是否真能用

配置来源与读取规则见 core/ai_config.py，本命令只负责把结果打印成人能看的样子。
"""

from django.core.management.base import BaseCommand

from core.ai_config import get_config, health, ping


class Command(BaseCommand):
    help = '检查 AI 接入配置；加 --ping 时实际发起一次最小请求验证连通性'

    def add_arguments(self, parser):
        parser.add_argument(
            '--ping', action='store_true',
            help='实际发起一次最小请求，验证 Key/地址/模型是否可用')

    def handle(self, *args, **options):
        info = health()
        cfg = get_config()

        self.stdout.write('')
        self.stdout.write('==== AI 接入配置 ====')
        self.stdout.write('  平台      : %s' % info['provider'])
        self.stdout.write('  接口地址  : %s' % info['base_url'])
        self.stdout.write('  模型      : %s' % (info['model'] or '（未配置）'))
        self.stdout.write('  Key       : %s' % (info['key_masked'] or '（未配置）'))
        self.stdout.write('  超时      : %s 秒' % info['timeout'])
        self.stdout.write('  温度      : %s' % info['temperature'])
        self.stdout.write('  最大输出  : %s tokens' % info['max_tokens'])
        if info['missing']:
            self.stdout.write('  缺失项    : %s' % '、'.join(info['missing']))
        self.stdout.write('  配置状态  : %s' % (
            '已配齐' if info['configured'] else '未配齐（业务自动降级到本地规则）'))
        self.stdout.write('  提示      : %s' % info['hint'])

        if not options['ping']:
            self.stdout.write('')
            if not info['configured']:
                self.stdout.write('填好 Key 后可执行：python manage.py ai_check --ping')
            else:
                self.stdout.write('想验证是否真能调通，加 --ping 再跑一次。')
            self.stdout.write('')
            return

        self.stdout.write('')
        self.stdout.write('==== 连通测试 ====')
        result = ping()
        if result['latency_ms'] is not None:
            self.stdout.write('  耗时      : %s ms' % result['latency_ms'])
        if result['ok']:
            self.stdout.write('  结果      : 通过')
            self.stdout.write('  平台回复  : %s' % (result['reply'] or '（空）'))
        else:
            self.stdout.write('  结果      : 失败（%s）' % result['status'])
            self.stdout.write('  原因      : %s' % result['detail'])
        self.stdout.write('')

        # 供脚本/CI 判断：未配齐或连通失败都以非 0 退出
        if not result['ok']:
            raise SystemExit(1)

        # 这条路径说明配置真的可用，业务侧无需再改代码
        self.stdout.write(self.style.SUCCESS(
            'AI 配置可用：患者端预问诊风险分级与摘要会走真实模型；'
            '医生端复核结论与参考意见由医生本人填写，不调用 AI。'))
        self.stdout.write('')
