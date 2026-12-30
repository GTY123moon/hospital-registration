"""医院门诊预约挂号系统 - 负载测试脚本（对应技术报告 4.3.6 性能测试）。

用法（先启动本机服务，勿打真实生产环境）：
    py -3.11 manage.py runserver 127.0.0.1:8899
    set MEDICAL_PATIENT_PHONE=13900000001
    set MEDICAL_PATIENT_PASSWORD=******
    locust -f performance/locustfile.py --headless -u 10 -r 2 -t 30s `
        --host http://127.0.0.1:8899 --csv docs/testing/perf/10u

说明：
- 所有任务均为只读页面 / 只读推荐接口，避免破坏演示库数据；
- 登录走真实表单，自动带 CSRF token 与 session cookie；
- 账号从环境变量读取，不写死密码，不提交到仓库；
- 仅用于本机或授权的独立测试环境。
"""
import os
import re

from locust import HttpUser, between, task


class VisitorUser(HttpUser):
    """未登录入口：身份选择 / 登录页 / 注册页。"""

    weight = 1
    wait_time = between(1, 3)

    @task(3)
    def role_select(self):
        self.client.get('/accounts/role/')

    @task(1)
    def login_page(self):
        self.client.get('/accounts/login/')

    @task(1)
    def register_page(self):
        self.client.get('/accounts/register/')


class PatientUser(HttpUser):
    """登录后的患者只读动线：工作台 → 科室 → 号源 → 推荐 → 我的预约。"""

    weight = 4
    wait_time = between(1, 2)

    def on_start(self):
        phone = os.environ.get('MEDICAL_PATIENT_PHONE')
        password = os.environ.get('MEDICAL_PATIENT_PASSWORD')
        if not phone or not password:
            raise RuntimeError('请先设置 MEDICAL_PATIENT_PHONE / MEDICAL_PATIENT_PASSWORD')
        page = self.client.get('/accounts/login/')
        match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
        data = {'phone': phone, 'password': password}
        if match:
            data['csrfmiddlewaretoken'] = match.group(1)
        resp = self.client.post('/accounts/login/', data=data, allow_redirects=False)
        if resp.status_code not in (200, 302):
            raise RuntimeError('患者压测账号登录失败：HTTP %s' % resp.status_code)
        self.dept_ids = []
        listing = self.client.get('/accounts/departments/')
        for dept_id in re.findall(r'/accounts/departments/(\d+)/schedules/', listing.text)[:5]:
            self.dept_ids.append(int(dept_id))

    @task(3)
    def dashboard(self):
        self.client.get('/accounts/', name='/accounts/ (工作台)')

    @task(2)
    def department_list(self):
        self.client.get('/accounts/departments/', name='/accounts/departments/ (科室列表)')

    @task(3)
    def schedule_list(self):
        if not self.dept_ids:
            return
        dept_id = self.dept_ids[0]
        self.client.get('/accounts/departments/%d/schedules/' % dept_id,
                        name='/accounts/departments/[id]/schedules/ (号源列表)')

    @task(3)
    def ai_recommend(self):
        self.client.get('/accounts/ai-recommend/',
                        params={'symptom': '最近反酸腹胀胃痛'},
                        name='/accounts/ai-recommend/ (科室推荐)')

    @task(2)
    def my_appointments(self):
        self.client.get('/accounts/appointments/', name='/accounts/appointments/ (我的预约)')

    @task(1)
    def messages(self):
        self.client.get('/accounts/messages/', name='/accounts/messages/ (站内消息)')

    @task(1)
    def booking_entry(self):
        self.client.get('/accounts/booking/entry/', name='/accounts/booking/entry/ (挂号入口)')
