-- =====================================================================
-- 医生身份证字段与医患顺序演示号升级（2026-12-29）
-- 库：hospital_registration
-- 内容：
--   1. doctor 增加 id_card_no，并加唯一索引；
--   2. 患者/医生顺序身份证由 Django 管理命令回填：
--      python manage.py normalize_sequential_id_cards --apply
-- 说明：医生列先允许 NULL，避免历史种子数据导入失败；应用层注册/编辑必填。
-- 特性：DDL 幂等，可重复执行；不删除医生历史数据。
-- =====================================================================

USE `hospital_registration`;

DROP PROCEDURE IF EXISTS `p_add_doctor_id_card`;
DELIMITER $$
CREATE PROCEDURE `p_add_doctor_id_card`()
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'doctor'
          AND COLUMN_NAME = 'id_card_no'
    ) THEN
        ALTER TABLE `doctor`
            ADD COLUMN `id_card_no` varchar(18) DEFAULT NULL
            COMMENT '身份证号（课设演示数据为2开头顺序号）'
            AFTER `doctor_id`;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'doctor'
          AND INDEX_NAME = 'uk_doctor_idcard'
    ) THEN
        ALTER TABLE `doctor`
            ADD UNIQUE KEY `uk_doctor_idcard` (`id_card_no`);
    END IF;
END$$
DELIMITER ;

CALL `p_add_doctor_id_card`();
DROP PROCEDURE IF EXISTS `p_add_doctor_id_card`;
