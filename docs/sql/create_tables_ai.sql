-- =============================================================================
-- 知识图谱、推荐留痕与履约统计（第 7 项科室智能排序、第 8 项号源驱动医师—时段推荐）
-- 说明：业务表统一由 SQL 脚本直建，Django 侧 managed=False 只做映射。
-- 执行：mysql -uroot -p hospital_registration < docs/sql/create_tables_ai.sql
-- 依赖：department、doctor、patient、schedule_slot、appointment、pre_assessment 已存在
-- =============================================================================
SET NAMES utf8mb4;

-- 1. 疾病锚点表：疾病 — 通用科室 — 本院科室，图谱的中间节点，用于异构消歧
CREATE TABLE IF NOT EXISTS dept_anchor (
    anchor_id     BIGINT       NOT NULL AUTO_INCREMENT COMMENT '锚点编号',
    disease_name  VARCHAR(100) NOT NULL COMMENT '疾病名称，全表唯一',
    generic_dept  VARCHAR(50)  NOT NULL COMMENT '通用科室，如“消化内科”',
    dept_id       BIGINT       NOT NULL COMMENT '本院科室',
    relation_type VARCHAR(20)  NOT NULL DEFAULT '直接对应' COMMENT '直接对应/近义合并/上级归属',
    evidence      VARCHAR(200)     NULL COMMENT '录入依据，便于复核图谱质量',
    status        TINYINT      NOT NULL DEFAULT 1 COMMENT '1 启用、0 停用',
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (anchor_id),
    UNIQUE KEY uk_anchor_disease (disease_name),
    KEY idx_anchor_dept (dept_id),
    CONSTRAINT fk_anchor_dept FOREIGN KEY (dept_id) REFERENCES department (dept_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT '疾病锚点表';

-- 2. 症状词表：症状词与别名指向锚点，支撑关键词通道召回
CREATE TABLE IF NOT EXISTS symptom_term (
    term_id   BIGINT      NOT NULL AUTO_INCREMENT COMMENT '症状词编号',
    term_name VARCHAR(50) NOT NULL COMMENT '症状词标准写法，全表唯一',
    alias     VARCHAR(200)    NULL COMMENT '别名，逗号分隔',
    term_type VARCHAR(20) NOT NULL DEFAULT '症状' COMMENT '症状/疾病/部位/人群限定',
    anchor_id BIGINT      NOT NULL COMMENT '所属锚点',
    weight    DECIMAL(3, 2) NOT NULL DEFAULT 1.00 COMMENT '0.00-1.00，双通道融合加权',
    status    TINYINT     NOT NULL DEFAULT 1 COMMENT '1 启用、0 停用',
    created_at DATETIME   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (term_id),
    UNIQUE KEY uk_term_name (term_name),
    KEY idx_term_anchor (anchor_id),
    CONSTRAINT fk_term_anchor FOREIGN KEY (anchor_id) REFERENCES dept_anchor (anchor_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT '症状词表';

-- 3. 科室推荐留痕表：一次预问诊的 Top-3 与理由，adopted 用于统计推荐效果
CREATE TABLE IF NOT EXISTS dept_recommendation (
    rec_id     BIGINT       NOT NULL AUTO_INCREMENT COMMENT '推荐编号',
    pre_id     BIGINT       NOT NULL COMMENT '预问诊编号',
    rank_no    TINYINT      NOT NULL COMMENT '名次 1-3',
    dept_id    BIGINT       NOT NULL COMMENT '推荐科室',
    score      DECIMAL(5, 2) NOT NULL COMMENT '0-100，双通道融合得分',
    channel    VARCHAR(20)  NOT NULL DEFAULT '融合' COMMENT '关键词/语义/融合/兜底',
    reason     VARCHAR(255)     NULL COMMENT '推荐理由',
    adopted    TINYINT      NOT NULL DEFAULT 0 COMMENT '1 患者采纳、0 未采纳',
    created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (rec_id),
    UNIQUE KEY uk_rec_rank (pre_id, rank_no),
    KEY idx_rec_dept (dept_id),
    CONSTRAINT fk_rec_pre FOREIGN KEY (pre_id) REFERENCES pre_assessment (pre_id),
    CONSTRAINT fk_rec_dept FOREIGN KEY (dept_id) REFERENCES department (dept_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT '科室推荐留痕表';

-- 4. 号源推荐留痕表：以“医师—日期—时段”为推荐单元，记录三项打分与总分
CREATE TABLE IF NOT EXISTS slot_recommendation (
    rec_slot_id      BIGINT       NOT NULL AUTO_INCREMENT COMMENT '号源推荐编号',
    patient_id       BIGINT           NULL COMMENT '患者编号，匿名浏览可为空',
    symptom_text     VARCHAR(255)     NULL COMMENT '症状文本，用于复核语义打分',
    dept_id          BIGINT       NOT NULL COMMENT '科室编号',
    doctor_id        BIGINT       NOT NULL COMMENT '推荐医师',
    slot_id          BIGINT       NOT NULL COMMENT '推荐号源时段',
    score_semantic   DECIMAL(5, 2) NOT NULL DEFAULT 0 COMMENT '症状—擅长方向语义匹配分',
    score_quota      DECIMAL(5, 2) NOT NULL DEFAULT 0 COMMENT '号源充裕度分',
    score_fulfillment DECIMAL(5, 2) NOT NULL DEFAULT 0 COMMENT '历史履约质量分',
    score_total      DECIMAL(5, 2) NOT NULL DEFAULT 0 COMMENT '加权总分',
    rank_no          TINYINT      NOT NULL DEFAULT 1 COMMENT '名次',
    reason           VARCHAR(255)     NULL COMMENT '推荐理由',
    adopted          TINYINT      NOT NULL DEFAULT 0 COMMENT '1 患者采纳、0 未采纳',
    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (rec_slot_id),
    KEY idx_recslot_doctor (doctor_id),
    KEY idx_recslot_slot (slot_id),
    KEY idx_recslot_dept (dept_id),
    CONSTRAINT fk_recslot_dept FOREIGN KEY (dept_id) REFERENCES department (dept_id),
    CONSTRAINT fk_recslot_doctor FOREIGN KEY (doctor_id) REFERENCES doctor (doctor_id),
    CONSTRAINT fk_recslot_slot FOREIGN KEY (slot_id) REFERENCES schedule_slot (slot_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT '号源推荐留痕表';

-- 5. 三张统计视图：报表与第 8 项履约质量打分共用，聚合口径固化，避免各页面各算一套
CREATE OR REPLACE VIEW v_doctor_reg_stats AS
SELECT d.doctor_id,
       u.name                                                      AS doctor_name,
       d.dept_id,
       dp.dept_name,
       COUNT(a.appointment_id)                                     AS appt_cnt,
       SUM(CASE WHEN a.status IN ('已取号', '已就诊') THEN 1 ELSE 0 END) AS checked_cnt,
       SUM(CASE WHEN a.status = '已就诊' THEN 1 ELSE 0 END)        AS visit_cnt,
       SUM(CASE WHEN a.status = '已取消' THEN 1 ELSE 0 END)        AS cancel_cnt,
       SUM(CASE WHEN a.status = '爽约' THEN 1 ELSE 0 END)          AS no_show_cnt,
       COALESCE(SUM(CASE WHEN a.status <> '已取消' THEN a.fee ELSE 0 END), 0) AS fee_sum,
       CASE WHEN SUM(CASE WHEN a.status IN ('已就诊', '爽约') THEN 1 ELSE 0 END) = 0
            THEN NULL
            ELSE ROUND(SUM(CASE WHEN a.status = '已就诊' THEN 1 ELSE 0 END)
                 / SUM(CASE WHEN a.status IN ('已就诊', '爽约') THEN 1 ELSE 0 END) * 100, 2)
       END                                                         AS fulfill_rate
FROM doctor d
JOIN sys_user u ON u.user_id = d.doctor_id
JOIN department dp ON dp.dept_id = d.dept_id
LEFT JOIN appointment a ON a.doctor_id = d.doctor_id
GROUP BY d.doctor_id, u.name, d.dept_id, dp.dept_name;

CREATE OR REPLACE VIEW v_dept_daily_stats AS
SELECT s.dept_id,
       dp.dept_name,
       s.work_date,
       COUNT(*)                                                    AS slot_cnt,
       SUM(s.total_quota)                                          AS total_quota,
       SUM(s.booked_qty)                                           AS booked_qty,
       SUM(s.remaining_quota)                                      AS remaining_quota,
       CASE WHEN SUM(s.total_quota) = 0 THEN 0
            ELSE ROUND(SUM(s.booked_qty) / SUM(s.total_quota) * 100, 2) END AS use_rate
FROM schedule_slot s
JOIN department dp ON dp.dept_id = s.dept_id
GROUP BY s.dept_id, dp.dept_name, s.work_date;

CREATE OR REPLACE VIEW v_patient_visit_stats AS
SELECT p.patient_id,
       u.name                                                      AS patient_name,
       p.medical_no,
       COUNT(a.appointment_id)                                     AS appt_cnt,
       SUM(CASE WHEN a.status = '已就诊' THEN 1 ELSE 0 END)        AS visit_cnt,
       SUM(CASE WHEN a.status = '爽约' THEN 1 ELSE 0 END)          AS no_show_cnt,
       SUM(CASE WHEN a.status = '已取消' THEN 1 ELSE 0 END)        AS cancel_cnt,
       CASE WHEN COUNT(a.appointment_id) = 0 THEN 0
            ELSE ROUND(SUM(CASE WHEN a.status = '爽约' THEN 1 ELSE 0 END)
                 / COUNT(a.appointment_id) * 100, 2) END             AS no_show_rate
FROM patient p
JOIN sys_user u ON u.user_id = p.patient_id
LEFT JOIN appointment a ON a.patient_id = p.patient_id
GROUP BY p.patient_id, u.name, p.medical_no;
