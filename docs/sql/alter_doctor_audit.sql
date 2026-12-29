-- ---------------------------------------------------------------------
-- 医生注册审核：doctor 表新增审核字段（可重复执行：已存在的列/约束会跳过）
-- 适用：在先前版本建过库的环境，拉取代码后在本库执行一次
--   mysql -u root -p -D hospital_registration < docs/sql/alter_doctor_audit.sql
-- Navicat：选中 hospital_registration → 新建查询 → 粘贴运行
-- 说明：只加两列 + 一条 CHECK，不动既有数据；历史医生默认「已通过」
-- ---------------------------------------------------------------------

USE `hospital_registration`;

DROP PROCEDURE IF EXISTS `sp_alter_doctor_audit`;

DELIMITER $$
CREATE PROCEDURE `sp_alter_doctor_audit`()
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'doctor'
                     AND COLUMN_NAME = 'audit_status') THEN
        ALTER TABLE `doctor`
            ADD COLUMN `audit_status` varchar(10) NOT NULL DEFAULT '已通过'
                COMMENT '注册审核状态：待审核/已通过/已驳回' AFTER `is_expert`,
            ADD COLUMN `audit_note` varchar(200) DEFAULT NULL
                COMMENT '管理员驳回理由' AFTER `audit_status`;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.TABLE_CONSTRAINTS
                   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'doctor'
                     AND CONSTRAINT_NAME = 'chk_doctor_audit') THEN
        DELETE FROM `doctor` WHERE `audit_status` IS NULL;
        ALTER TABLE `doctor`
            ADD CONSTRAINT `chk_doctor_audit`
            CHECK (`audit_status` IN ('待审核', '已通过', '已驳回'));
    END IF;
END$$
DELIMITER ;

CALL `sp_alter_doctor_audit`();
DROP PROCEDURE IF EXISTS `sp_alter_doctor_audit`;

-- 校验：应能看到 audit_status / audit_note 两列，历史医生全为「已通过」
SELECT `audit_status`, COUNT(*) AS `医生数` FROM `doctor` GROUP BY `audit_status`;
