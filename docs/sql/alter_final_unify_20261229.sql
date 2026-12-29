-- =====================================================================
-- 最终统一版本增量升级脚本（2026-12-29）
-- 库：hospital_registration
-- 内容：
--   1. appointment 增加扫码取号时间 checkin_time
--   2. appointment 增加患者端逻辑删除时间 patient_deleted_at
--   3. 增加患者可见预约列表联合索引
-- 特性：幂等，可重复执行；不删除历史数据，不修改既有状态枚举。
-- 账号规范化、密码哈希、身份证校验位与演示数据清理由 Django 管理命令完成：
--   python manage.py normalize_demo_accounts
--   python manage.py remediate_demo_data
--   python manage.py reset_demo_passwords --confirm-local-demo
-- =====================================================================

USE `hospital_registration`;

DROP PROCEDURE IF EXISTS `p_final_unify_alter_appointment`;
DELIMITER $$
CREATE PROCEDURE `p_final_unify_alter_appointment`()
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'appointment'
          AND COLUMN_NAME = 'checkin_time'
    ) THEN
        ALTER TABLE `appointment`
            ADD COLUMN `checkin_time` datetime DEFAULT NULL
            COMMENT '扫码自助取号时间' AFTER `cancel_time`;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'appointment'
          AND COLUMN_NAME = 'patient_deleted_at'
    ) THEN
        ALTER TABLE `appointment`
            ADD COLUMN `patient_deleted_at` datetime DEFAULT NULL
            COMMENT '患者端逻辑删除/隐藏时间；管理员与医生侧保留'
            AFTER `checkin_time`;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'appointment'
          AND INDEX_NAME = 'idx_appt_patient_visible'
    ) THEN
        ALTER TABLE `appointment`
            ADD KEY `idx_appt_patient_visible` (`patient_id`, `patient_deleted_at`);
    END IF;
END$$
DELIMITER ;

CALL `p_final_unify_alter_appointment`();
DROP PROCEDURE IF EXISTS `p_final_unify_alter_appointment`;
