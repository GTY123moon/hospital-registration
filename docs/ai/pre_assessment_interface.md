# AI 预问诊报告 · 医生端读取与复核接口说明（实验第 10 项）

> 适用对象：成员 2（医生端）。本说明只约定**数据读取规范与复核写入口径**；
> 患者端采集、报告生成与落库由组长完成，医生端不重复建设 AI 接入与写库逻辑。
> 报告关联预约单（`appointment_id` 一对一），不新增业务表。

## 1. 数据模型与表

- ORM：`core.models.PreAssessment`，对应表 `pre_assessment`（`managed=False`，勿执行 makemigrations）。
- 与预约单 `Appointment` 为一对一：`PreAssessment.appointment`（db_column `appointment_id`）。
- 一条预约单最多一份报告；报告不存在时按“无预问诊”处理，不要新建空报告。

## 2. 字段含义

| 字段 | 类型 | 含义 | 医生端用途 |
| --- | --- | --- | --- |
| `pre_id` | bigint | 预问诊报告编号 | 主键，展示与回传用 |
| `appointment_id` | bigint | 关联预约单 ID（唯一） | 关联 `Appointment`，取患者、号源、就诊信息 |
| `chief_complaint` | text | 主诉（患者主要症状） | 接诊首要参考 |
| `present_illness` | text | 现病史（持续时间、伴随情况） | 病史参考 |
| `allergy_history` | text | 过敏史 | 用药安全提示 |
| `past_history` | text | 既往史（既往疾病、手术、慢性病） | 病史参考 |
| `matched_dept` | varchar(100) | AI 推荐科室名，可能为空 | 辅助参考，不作强制依据 |
| `risk_level` | varchar(20) | 风险提示：`高危` / `中低危` | 仅辅助警示，见第 6 节口径 |
| `ai_summary` | text | AI 生成的简洁病史摘要 | 接诊前快速浏览 |
| `structured_report` | text | 结构化报告 JSON（见第 4 节） | 留存原始陈述、生成来源与元数据 |
| `review_result` | varchar(20) | 医生复核结果：`已采纳` / `已修正` / `已否决`；`NULL` = 待复核 | 复核状态展示 |
| `review_comment` | text | 医生复核意见，可空 | 修正说明 / 否决理由 |
| `created_at` | datetime | 报告生成时间 | 时间排序 |

> 患者未填写的采集项落库为 `未提供`（常量 `core.pre_assessment_service.MISSING`），
> 展示时可直接原样显示，不要据此推断患者“没有相关病史”。

## 3. 按预约单查询（ORM 示例）

```python
from core.models import PreAssessment, Appointment

# 1) 取某一预约单的报告（无报告返回 None）
report = PreAssessment.objects.filter(
    appointment_id=appointment_id
).select_related('appointment').first()

# 2) 当前医生名下全部带预问诊的预约报告
#    doctor_id 来自医生登录会话（staff_doctor_id）
reports = PreAssessment.objects.filter(
    appointment__doctor_id=doctor_id
).select_related('appointment', 'appointment__patient', 'appointment__doctor')
```

## 4. `structured_report` JSON 格式

`structured_report` 为 JSON 字符串，读取时先 `json.loads`，解析失败按“无结构化元数据”兜底，不报错打断页面：

```json
{
  "raw": {
    "chief_complaint": "患者原始主诉",
    "present_illness": "患者原始现病史",
    "allergy_history": "患者原始过敏史",
    "past_history": "患者原始既往史"
  },
  "structured": {
    "chief_complaint": "规整后主诉",
    "present_illness": "规整后现病史",
    "allergy_history": "规整后过敏史",
    "past_history": "规整后既往史"
  },
  "summary": "AI 病史摘要（与 ai_summary 一致）",
  "risk_level": "中低危",
  "matched_dept": "消化内科",
  "source": "硅基流动",
  "generated_at": "2026-12-28T10:30:00.123456+08:00"
}
```

- `raw`：患者填写原话，保留不被 AI 结论覆盖；
- `structured`：规整后的结构化病史；
- `source`：实际生成来源。远程大模型时为平台名（如 `硅基流动`、`阿里百炼`、`豆包方舟`）；
  未配置 Key、调用失败或返回异常 JSON 时为 `本地规则降级`；
- `generated_at`：报告生成时间（ISO 8601）。

## 5. 复核写入规范（成员 2 实现）

复核状态枚举与建表 CHECK 约束一致，写入时只能取以下值：

| `review_result` | 含义 | 建议动作 |
| --- | --- | --- |
| `NULL`（待复核） | 患者刚提交，医生尚未处理 | 列表“待复核”标记 |
| `已采纳` | 报告内容与面诊一致，采纳为接诊参考 | 可填 `review_comment` 补充说明 |
| `已修正` | 报告部分有误，医生已在系统内修正病史 | `review_comment` 注明修正点；必要时同步更新病史字段 |
| `已否决` | 报告不纳入接诊参考 | `review_comment` 注明否决理由 |

写入约束：

- **权限**：只能复核本人预约患者的报告；先校验 `appointment.doctor_id == 当前医生`，跨医生报告不可读、不可写。
- **状态锁定**：报告一旦被复核（`review_result` 非空），患者端不能再覆盖；该约束已在 `core.pre_assessment_service` 落库逻辑中保证，医生端不要开放患者改写入口。
- **日志**：复核动作可通过 `core.log_service.write_log` 留痕；**不要**把主诉、病史等敏感文本写进 `operation_log`。
- 复核写库建议在事务内重新锁定 `PreAssessment` 与 `Appointment`，避免并发覆盖。

## 6. 风险与免责口径

- `risk_level` 是课设风险提示枚举（`高危` / `中低危`），**不是临床风险评估结论**；
  页面不得把“中低危 / 未触发警示”展示为“患者安全、无风险”。
- 预问诊报告与 AI 摘要仅为接诊前辅助材料，**不构成诊断、用药或治疗意见**，
  最终判断以医生面诊与检查结果为准；页面需保留该免责说明。
- 历史终态预约（已取消 / 已就诊 / 爽约）的报告保留查看，不重新生成；
  改约产生的新预约单不会自动迁移旧报告（当前产品口径）。
