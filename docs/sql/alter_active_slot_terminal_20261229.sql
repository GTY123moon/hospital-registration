-- =====================================================================
-- 预约号源唯一约束口径修正（2026-12-29）
-- 库：hospital_registration
-- 问题：
--   active_slot_id 原逻辑只把“已取消”置空，导致“已就诊/爽约”等终态单
--   仍占用 (patient_id, slot_id) 唯一索引，患者完成就诊后无法重新挂同一号源。
-- 修正：
--   仅“预约/已取号”属于未结束预约并参与唯一约束；
--   已就诊、已取消、爽约均将 active_slot_id 置空。
-- 特性：幂等，可重复执行；不删除预约历史数据。
-- =====================================================================

USE `hospital_registration`;

DROP PROCEDURE IF EXISTS `p_fix_active_slot_terminal`;
DELIMITER $$
CREATE PROCEDURE `p_fix_active_slot_terminal`()
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'appointment'
          AND INDEX_NAME = 'uk_appt_patient_active_slot'
    ) THEN
        ALTER TABLE `appointment` DROP INDEX `uk_appt_patient_active_slot`;
    END IF;

    ALTER TABLE `appointment`
        MODIFY COLUMN `active_slot_id` bigint
        GENERATED ALWAYS AS (
            CASE WHEN `status` IN ('预约', '已取号') THEN `slot_id` ELSE NULL END
        ) VIRTUAL
        COMMENT '未结束预约对应的号源；已就诊/已取消/爽约置空，供唯一约束使用';

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'appointment'
          AND INDEX_NAME = 'uk_appt_patient_active_slot'
    ) THEN
        ALTER TABLE `appointment`
            ADD UNIQUE KEY `uk_appt_patient_active_slot`
            (`patient_id`, `active_slot_id`);
    END IF;
END$$
DELIMITER ;

CALL `p_fix_active_slot_terminal`();
DROP PROCEDURE IF EXISTS `p_fix_active_slot_terminal`;
