# 门诊预约挂号系统

> 软件工程实验项目 · Django 单体分层（MTV）· B/S 架构

## 一、项目背景

本系统面向医院门诊场景，支持患者在线查询科室与医生、预约出诊号源、查看本人预约记录；医生维护出诊信息与接诊记录；管理员开通职工账号、维护科室与医生信息、配置号源排班并审计操作日志。系统不提供在线问诊、电子处方、药品管理与视频通话。

## 二、系统用户

- **患者**：注册登录、查询科室/医生与号源、提交预约、查看本人预约记录与健康档案。
- **医生**：登录医生工作台，查看出诊与号源信息、维护个人出诊资料、查看接诊记录。
- **管理员**：开通并维护患者/医生账号，管理科室与医生信息，配置号源排班，查询操作日志。

## 三、非功能需求

| 属性 | 要求 |
|---|---|
| 并发性能 | 支持多用户同时查询号源与提交预约，页面响应时间在可接受范围内，AI 分级摘要接口超时自动降级 |
| 可用性 | 号源与排班信息可正常查看；未配置 AI Key 时挂号主流程仍可离线跑通 |
| 安全性 | 职工账号由后台统一开通，不可自助注册；所有关键操作写入操作日志，按日志号可回溯 |
| 数据一致性 | 号源、预约、账号信息以 MySQL 为唯一数据源；业务表由 SQL 脚本直建，不在代码里私自改表结构 |
| 易用性 | 患者端操作步骤简短，界面适配主流 PC 浏览器分辨率 |
| 兼容性 | 支持 PC 浏览器访问，界面适配主流分辨率 |

## 四、核心概念

- **预约挂号**：患者选择科室与医生后，在可预约号源中选择就诊时段提交预约；预约记录可在本人工作台查看。
- **号源 / 排班**：医生的出诊时段与可约名额由排班号源表维护，是患者可预约的基础。
- **AI 风险分级与荐科辅助**：患者填写主诉后，AI 做风险分级与病情摘要，并辅助匹配科室；AI 只提供参考，不替代医生判断，最终结论由人工出具。
- **操作留痕**：登录、资料修改、账号开通、排班调整等关键动作记录到操作日志，便于审计回溯。

## 五、功能范围（当前阶段：骨架裁剪完成，业务功能逐步迭代）

| 模块 | 功能 |
|---|---|
| 用户注册登录 | 身份选择入口；患者自助注册并手机号密码登录；职工（医生/管理员）后台开通账号、内部密钥登录，按角色路由到对应工作台 |
| 患者端 | 患者工作台、个人中心与健康档案；后续接入科室/医生号源查询、预约提交、我的预约 |
| 医生端 | 医生工作台、个人出诊资料；后续接入号源查看、接诊记录、AI 摘要复核建议 |
| 管理员端 | 账号开通与维护、科室与医生信息维护、操作日志审计；后续接入号源排班配置 |
| AI 辅助 | 患者端科室智能推荐、医生—时段融合推荐；风险分级与病情摘要、医生端病历摘要复核建议；未配置 Key 时降级本地规则 |

## 六、技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.11 + Django 4.2（MTV 分层） |
| 数据库 | MySQL 8.0，pymysql 驱动 |
| 前端 | 原生 HTML + CSS / JS（无前端框架） |
| 版本控制 | Git + GitHub |

## 七、目录结构

> 业务代码包目录沿用旧工程包名 `medical_platform`，未改名；业务 app 为 `accounts / doctor / adminpanel`。

```
hospital-registration/
├── manage.py                  # Django 命令入口
├── check_ai.py                # AI 链路连通性自测（python check_ai.py）
├── requirements.txt           # 主依赖清单
├── requirements-ai.txt        # AI 荐科可选依赖（语义向量模型，不装走规则降级）
├── README.md                  # 项目说明（本文件）
├── .gitignore                 # 忽略规则
│
├── medical_platform/          # 工程配置：settings / urls / wsgi / asgi（组长维护）
├── accounts/                  # 患者端：登录注册、患者工作台、个人中心
├── doctor/                    # 医生端：工作台、出诊资料
├── adminpanel/                # 管理员后台：账号、科室医生、日志审计
├── core/                      # 公共层：业务表 ORM 映射、AI 接入层、日志服务
│
├── templates/                 # HTML 页面模板（base.html + 各角色子目录）
├── static/                    # css / js / 图片
└── docs/                      # 设计文档、SQL 脚本与 UML 图
```

## 八、本地启动

> 每个人在自己本机 MySQL 建独立库，数据库不共享；不要把本机密码、Key 提交到仓库。

1. 安装依赖：

```
python -m pip install -r requirements.txt
```

2. 初始化数据库：在本机 MySQL 按顺序执行 `docs/sql/` 下脚本，创建 `hospital_registration` 库与 9 张业务表并灌入演示数据：

```
mysql -uroot -p < docs/sql/create_tables_reg.sql
mysql -uroot -p < docs/sql/seed_reg.sql
mysql -uroot -p < docs/sql/seed_expand.sql
```

> 若 `mysql` 未加入 PATH，改用 MySQL 安装目录 `bin\mysql.exe` 的全路径。`create_tables_reg.sql` 自带 `DROP DATABASE` 重建；`seed_reg.sql` 可重复执行（先清空再灌入）。`seed_expand.sql` 为演示数据增量扩充（科室 +6 / 医生 +12 / 患者 +12 / 号源 +36 / 预约 +24 / 预问诊 +19 / 日志补充），在 `seed_reg.sql` 之后执行，不清空既有数据；新增账号密码同为 `demo123456`。该脚本按固定 ID 段插入，重复执行前需先清理本段 ID，避免唯一键/外键冲突。

3. 填写本机私有配置：把 `medical_platform/local_settings.example.py` 复制为同目录 `local_settings.py`，填入本机 MySQL 密码（AI Key 可选，不填走本地降级）。`local_settings.py` 已被 `.gitignore` 排除，不提交。

4. 初始化 Django 内置框架表：业务 9 张表由 SQL 直建（`managed=False`），**不要**执行 `makemigrations`；首次启动前执行一次：

```
python manage.py migrate
```

该操作只创建 session / auth / admin 等内置框架表（登录态依赖 session 表），不会改动业务表。

5. 启动开发服务器：

```
python manage.py runserver
```

浏览器访问 `http://127.0.0.1:8000`，根路径进入身份选择页。各端前缀：`/accounts/`、`/doctor/`、`/adminpanel/`。

### 演示账号（密码统一 `demo123456`）

- **管理员**：工作账号 `40000000`，内部密钥 `demo123456`。
- **患者**：手机号 `10000001`（王芳）/ `10000002`（李强），密码 `demo123456`；也可在注册页自助注册新患者。
- **医生**：工作账号 `20000001`（陈建国）/ `20000002`（赵雪梅），内部密钥 `demo123456`；扩充脚本另含医生 `20000201`–`20000212`、患者 `10000101`–`10000112`，密码相同。

## 九、AI 大模型接入（可选，不配也能离线跑）

系统通过平台无关的 OpenAI 兼容接口接大模型，切换平台只改三个配置项，业务代码不动；未填 Key 或接口超时时，患者端分级摘要、医生端复核建议两条链路自动降级本地规则，演示流程不报错。

**选型建议（课设演示）**：首推硅基流动 `Qwen/Qwen2.5-7B-Instruct`——免费档、非思考链响应快、中文表现好，在硅基流动控制台注册领取 `sk-` Key；现有默认端点与模型 ID 已配好，只需填 Key。

| 平台 | 模型 ID | 接口地址（chat/completions 完整路径） | 备注 |
|---|---|---|---|
| 硅基流动（默认） | `Qwen/Qwen2.5-7B-Instruct` | `https://api.siliconflow.cn/v1/chat/completions` | 免费档，非思考链响应快，国内站需实名 |
| 阿里百炼 | `qwen-turbo` | `https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions` | 按量付费，稳定 |
| 火山方舟 | `ep-xxxx`（接入点 ID） | `https://ark.cn-beijing.volces.com/api/v3/chat/completions` | 付费；fast 档位未开通时自动回退常规档 |

**配置方式**（二选一，环境变量优先于本地文件）：

- 在 `medical_platform/local_settings.py` 写（该文件已被 `.gitignore` 排除，不进仓库）：

```python
os.environ.setdefault('AI_BASE_URL', 'https://api.siliconflow.cn/v1/chat/completions')
os.environ.setdefault('AI_API_KEY', '你的密钥')
os.environ.setdefault('AI_MODEL', 'Qwen/Qwen2.5-7B-Instruct')
```

- 或在系统环境变量中设置同名 `AI_BASE_URL / AI_API_KEY / AI_MODEL`。

**连通性自测**：工程根目录执行 `python check_ai.py`，逐条打印配置识别、患者端分级摘要、医生端复核建议走的是远程平台还是本地降级；填好 Key 后重跑，远程条目应显示对应平台来源。

### 本地语义科室推荐（实验第 7 项，可选依赖）

患者端「AI 智能导诊」走双通道：知识图谱 / 关键词通道（K，纯 Python 离线可用）+ 本地多语言 Sentence-BERT 语义向量通道（V），融合分 `S = 0.4·K + 0.6·V`；语义模型未安装、未下载或加载失败时自动降级到规则通道，主流程不中断。

- 可选依赖：`python -m pip install -r requirements-ai.txt`；模型权重存放在 `local_models/`（已被 `.gitignore` 排除，不进仓库）。
- 评测样本与脚本：`docs/ai/department_eval.json`、`docs/ai/evaluate.py`，执行 `python docs/ai/evaluate.py` 输出三通道 Top-1 / Top-3 / 覆盖率，结果写入 `docs/ai/eval_result.json`。
- 说明：当前候选科室仅 3 个，Top-3 区分度有限，扩充候选科室与标注样本后复测；该知识图谱为规则三元组邻接表，不是训练得到的知识图谱嵌入（KGE）模型。

### 本地语义医生—时段推荐（实验第 8 项，可选依赖）

在科室推荐基础上，以**号源时段（ScheduleSlot）**为推荐单元，从真实库召回未来可约、未停诊、医生/科室有效且仍有剩余名额的排班，融合排序输出最多 3 条可直接跳转预约的号源：

- 融合评分（初始方案，权重待评测样本验证）：`S = 0.65·M + 0.25·Q + 0.10·H`；M 为主诉与医生擅长方向语义匹配，Q 为号源充裕度 `remaining/total`，H 为历史履约率 `(已就诊+1)/(已就诊+爽约+2)`，与爽约率 R 互补、不重复加权。
- 语义模型：多语言 MPNet `paraphrase-multilingual-mpnet-base-v2`（768 维），权重存于 `local_models/doctor_encoder`（已被 `.gitignore` 排除，不进仓库）；MPNet 不可用时回退第 7 项 MiniLM，再退回关键词规则，并在结果中标注实际使用的模型或降级算法。
- 候选过滤：未来日期、未停诊、剩余名额 > 0、医生与科室账号有效、医生与排班科室一致，并排除本人尚未取消预约占用的号源；已取消、未来预约不计入爽约，无历史样本时履约分取中性 0.5 并标注「样本不足」。
- 推荐仅做排序展示，**不生成预约、不扣减号源**；真正下单仍走 `create_appointment` 重新校验并发与名额。
- 评测样本与脚本：`docs/ai/doctor_eval.json`、`docs/ai/evaluate_doctor.py`，对比纯语义排序与号源驱动融合排序的 Top-1 / Top-3 / 推荐率 / 空标签误推荐，结果写入 `docs/ai/doctor_eval_result.json`。医生、号源、履约为脚本内合成数据，仅检验排序算法行为，不代表真实医疗适配效果。

## 十、开发约定

- AI 为系统内部辅助组件，**不是外部 Actor**；AI 结果标注"仅供参考"，最终诊疗责任归执业医生，复核全程留痕。
- 角色、预约状态等枚举值以 `docs/` 中的数据库表清单为准，不在代码里私自改写法。
- 公共表字段一旦定好不私自修改；确需调整表结构，先在组内沟通，由负责人统一维护。
- 代码不提交本地数据库、缓存、密钥和个人 IDE 配置（见 `.gitignore`）。
- 业务表由 SQL 脚本直建，不要对 `core.models` 执行 `makemigrations` 生成业务迁移。
