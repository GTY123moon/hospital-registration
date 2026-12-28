-- ============================================================================
-- 兼容迁移：号源/预约时段由 ENUM('上午','下午') 扩容为 VARCHAR(20)
-- 日期：2026-12-28
-- 说明：
--   1. 历史数据（上午/下午）原样保留，前端映射为具体接诊区间展示；
--   2. 新排班可写入具体半小时区间，如 08:30-09:00；
--   3. appointment.period 是下单时的时段快照，必须同步扩容，否则写入具体
--      时段会因 ENUM 严格模式报错；
--   4. 只改列类型，不删数据、不改唯一键与外键，可重复执行（MODIFY 幂等）。
-- 导入：mysql -uroot -p hospital_registration < alter_period_to_varchar.sql
-- ============================================================================

ALTER TABLE `schedule_slot`
    MODIFY COLUMN `period` VARCHAR(20) NOT NULL
    COMMENT '时段（上午/下午或 HH:MM-HH:MM）';

ALTER TABLE `appointment`
    MODIFY COLUMN `period` VARCHAR(20) NOT NULL
    COMMENT '时段快照（上午/下午或 HH:MM-HH:MM）';
