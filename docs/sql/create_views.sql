-- ============================================================
-- 统计视图：科室每日号源利用
-- 用途：管理端「统计」页（/adminpanel/stats/，页签“科室”）的
--       “科室每日号源利用”表格，由 adminpanel.views.workload 读取。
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
