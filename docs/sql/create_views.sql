-- ============================================================
-- 统计视图：科室每日号源利用 / 医生履约质量 / 患者就诊与爽约
-- 用途：管理端「统计」页（/adminpanel/stats/）三个页签的聚合数据，
--       由 adminpanel.views.workload 读取；履约视图同时是第 8 项
--       号源推荐的履约打分输入。
--
-- 为什么单独一个脚本：workload 视图里写的是
--       SELECT * FROM v_dept_daily_stats ...
-- 但建表脚本与演示数据脚本都没有创建过这个视图，所以任何按
-- README 初始化完的库，点“今日运行 → 看统计”都会报
--       (1146, "Table 'hospital_registration.v_dept_daily_stats' doesn't exist")
--
-- 执行方式（已有库只需跑一次，可重复执行）：
--   mysql -uroot -p < docs/sql/create_views.sql
-- 或指定库名：
--   mysql -uroot -p hospital_registration < docs/sql/create_views.sql
-- ============================================================

USE `hospital_registration`;

-- 每行 = 某科室在某一天（含上午/下午各时段汇总）的号源供给与使用情况
CREATE OR REPLACE VIEW `v_dept_daily_stats` AS
SELECT
    s.`work_date`                                   AS `work_date`,
    s.`dept_id`                                     AS `dept_id`,
    dp.`dept_name`                                  AS `dept_name`,
    COUNT(*)                                        AS `slot_cnt`,
    SUM(s.`total_quota`)                            AS `total_quota`,
    SUM(s.`booked_qty`)                             AS `booked_qty`,
    SUM(s.`remaining_quota`)                        AS `remaining_quota`,
    SUM(CASE WHEN s.`status` = 0 THEN 1 ELSE 0 END) AS `stop_cnt`,
    ROUND(SUM(s.`booked_qty`) * 100 / NULLIF(SUM(s.`total_quota`), 0), 1) AS `use_rate`
FROM `schedule_slot` s
JOIN `department` dp ON dp.`dept_id` = s.`dept_id`
GROUP BY s.`work_date`, s.`dept_id`, dp.`dept_name`;

-- 每行 = 某医生的履约质量（到诊、取消、爽约与号费合计），也是第 8 项号源推荐的履约打分输入
CREATE OR REPLACE VIEW `v_doctor_reg_stats` AS
SELECT
    d.`doctor_id`                                                      AS `doctor_id`,
    u.`name`                                                           AS `doctor_name`,
    d.`dept_id`                                                        AS `dept_id`,
    dp.`dept_name`                                                     AS `dept_name`,
    COUNT(a.`appointment_id`)                                          AS `appt_cnt`,
    SUM(CASE WHEN a.`status` IN ('已取号', '已就诊') THEN 1 ELSE 0 END)  AS `checked_cnt`,
    SUM(CASE WHEN a.`status` = '已就诊' THEN 1 ELSE 0 END)               AS `visit_cnt`,
    SUM(CASE WHEN a.`status` = '已取消' THEN 1 ELSE 0 END)               AS `cancel_cnt`,
    SUM(CASE WHEN a.`status` = '爽约' THEN 1 ELSE 0 END)                 AS `no_show_cnt`,
    COALESCE(SUM(CASE WHEN a.`status` <> '已取消' THEN a.`fee` ELSE 0 END), 0) AS `fee_sum`,
    ROUND(SUM(CASE WHEN a.`status` = '已就诊' THEN 1 ELSE 0 END) * 100
          / NULLIF(SUM(CASE WHEN a.`status` IN ('已就诊', '爽约') THEN 1 ELSE 0 END), 0), 2) AS `fulfill_rate`
FROM `doctor` d
JOIN `sys_user` u ON u.`user_id` = d.`doctor_id`
JOIN `department` dp ON dp.`dept_id` = d.`dept_id`
LEFT JOIN `appointment` a ON a.`doctor_id` = d.`doctor_id`
GROUP BY d.`doctor_id`, u.`name`, d.`dept_id`, dp.`dept_name`;

-- 每行 = 某患者的就诊与爽约情况；爽约率分母含取消单，取消单独计数
CREATE OR REPLACE VIEW `v_patient_visit_stats` AS
SELECT
    p.`patient_id`                                                     AS `patient_id`,
    u.`name`                                                           AS `patient_name`,
    p.`medical_no`                                                     AS `medical_no`,
    COUNT(a.`appointment_id`)                                          AS `appt_cnt`,
    SUM(CASE WHEN a.`status` = '已就诊' THEN 1 ELSE 0 END)               AS `visit_cnt`,
    SUM(CASE WHEN a.`status` = '爽约' THEN 1 ELSE 0 END)                 AS `no_show_cnt`,
    SUM(CASE WHEN a.`status` = '已取消' THEN 1 ELSE 0 END)               AS `cancel_cnt`,
    ROUND(SUM(CASE WHEN a.`status` = '爽约' THEN 1 ELSE 0 END) * 100
          / NULLIF(COUNT(a.`appointment_id`), 0), 2)                   AS `no_show_rate`
FROM `patient` p
JOIN `sys_user` u ON u.`user_id` = p.`patient_id`
LEFT JOIN `appointment` a ON a.`patient_id` = p.`patient_id`
GROUP BY p.`patient_id`, u.`name`, p.`medical_no`;
