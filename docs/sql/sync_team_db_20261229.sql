-- =====================================================================
-- 组员数据库同步脚本（2026-12-29）
-- 库名：hospital_registration
--
-- 作用：
--   1. 备份 patient / doctor 表；
--   2. doctor 表新增身份证字段和唯一索引；
--   3. 按 sys_user.phone 升序重排：
--        患者：100000000000000001、100000000000000002 ...
--        医生：200000000000000001、200000000000000002 ...
--   4. 修复 appointment.active_slot_id 唯一约束口径：
--      已就诊、已取消、爽约等终态预约不再占用号源唯一键。
--
-- 特性：幂等，可重复执行；不删除业务数据。
-- 注意：第 3 步会覆盖原有 patient.id_card_no 和 doctor.id_card_no。
--       如需保留原身份证，先使用本脚本自动生成的备份表。
-- =====================================================================

USE `hospital_registration`;

-- ---------------------------------------------------------------------
-- 0. 执行前备份（备份表已存在时不会覆盖）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `patient_bak_idcard_20261229` AS
SELECT * FROM `patient`;

CREATE TABLE IF NOT EXISTS `doctor_bak_idcard_20261229` AS
SELECT * FROM `doctor`;

-- ---------------------------------------------------------------------
-- 1. 修复 appointment 终态预约仍占用唯一索引的问题
--    仅“预约 / 已取号”参与 (patient_id, active_slot_id) 唯一约束。
-- ---------------------------------------------------------------------
SET @drop_appt_uk_sql := (
    SELECT IF(
        COUNT(*) > 0,
        'ALTER TABLE `appointment` DROP INDEX `uk_appt_patient_active_slot`',
        'SELECT 1'
    )
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'appointment'
      AND INDEX_NAME = 'uk_appt_patient_active_slot'
);
PREPARE stmt FROM @drop_appt_uk_sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

ALTER TABLE `appointment`
    MODIFY COLUMN `active_slot_id` bigint
    GENERATED ALWAYS AS (
        CASE WHEN `status` IN ('预约', '已取号') THEN `slot_id` ELSE NULL END
    ) VIRTUAL
    COMMENT '未结束预约对应的号源；已就诊/已取消/爽约置空，供唯一约束使用';

SET @add_appt_uk_sql := (
    SELECT IF(
        COUNT(*) = 0,
        'ALTER TABLE `appointment` ADD UNIQUE KEY `uk_appt_patient_active_slot` (`patient_id`, `active_slot_id`)',
        'SELECT 1'
    )
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'appointment'
      AND INDEX_NAME = 'uk_appt_patient_active_slot'
);
PREPARE stmt FROM @add_appt_uk_sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---------------------------------------------------------------------
-- 2. doctor 表新增身份证字段（先允许 NULL，避免旧种子数据导入失败）
-- ---------------------------------------------------------------------
SET @add_doctor_idcard_col_sql := (
    SELECT IF(
        COUNT(*) = 0,
        'ALTER TABLE `doctor` ADD COLUMN `id_card_no` varchar(18) DEFAULT NULL COMMENT ''身份证号（课设演示数据为2开头顺序号）'' AFTER `doctor_id`',
        'SELECT 1'
    )
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'doctor'
      AND COLUMN_NAME = 'id_card_no'
);
PREPARE stmt FROM @add_doctor_idcard_col_sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

ALTER TABLE `doctor`
    MODIFY COLUMN `id_card_no` varchar(18) DEFAULT NULL
    COMMENT '身份证号（课设演示数据为2开头顺序号）';

-- ---------------------------------------------------------------------
-- 3. 先改成临时唯一值，避免重排过程中与旧号码发生唯一键冲突
--    T + 17 位档案ID，总长度不超过 18 位。
-- ---------------------------------------------------------------------
UPDATE `patient`
SET `id_card_no` = CONCAT('T', LPAD(`patient_id`, 17, '0'));

UPDATE `doctor`
SET `id_card_no` = CONCAT('T', LPAD(`doctor_id`, 17, '0'));

-- ---------------------------------------------------------------------
-- 4. 按登录账号升序生成患者 1 开头顺序号
-- ---------------------------------------------------------------------
WITH `patient_seq` AS (
    SELECT
        p.`patient_id`,
        ROW_NUMBER() OVER (
            ORDER BY
                CASE WHEN u.`phone` IS NULL OR u.`phone` = '' THEN 1 ELSE 0 END,
                u.`phone`,
                p.`patient_id`
        ) AS `rn`
    FROM `patient` p
    LEFT JOIN `sys_user` u
        ON u.`user_id` = p.`patient_id`
       AND u.`role_type` = 1
)
UPDATE `patient` p
JOIN `patient_seq` s
  ON s.`patient_id` = p.`patient_id`
SET p.`id_card_no` = CONCAT('1', LPAD(s.`rn`, 17, '0'));

-- ---------------------------------------------------------------------
-- 5. 按登录账号升序生成医生 2 开头顺序号
-- ---------------------------------------------------------------------
WITH `doctor_seq` AS (
    SELECT
        d.`doctor_id`,
        ROW_NUMBER() OVER (
            ORDER BY
                CASE WHEN u.`phone` IS NULL OR u.`phone` = '' THEN 1 ELSE 0 END,
                u.`phone`,
                d.`doctor_id`
        ) AS `rn`
    FROM `doctor` d
    LEFT JOIN `sys_user` u
        ON u.`user_id` = d.`doctor_id`
       AND u.`role_type` = 2
)
UPDATE `doctor` d
JOIN `doctor_seq` s
  ON s.`doctor_id` = d.`doctor_id`
SET d.`id_card_no` = CONCAT('2', LPAD(s.`rn`, 17, '0'));

-- ---------------------------------------------------------------------
-- 6. 医生身份证唯一索引（回填完成后再加）
-- ---------------------------------------------------------------------
SET @add_doctor_idcard_uk_sql := (
    SELECT IF(
        COUNT(*) = 0,
        'ALTER TABLE `doctor` ADD UNIQUE KEY `uk_doctor_idcard` (`id_card_no`)',
        'SELECT 1'
    )
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'doctor'
      AND INDEX_NAME = 'uk_doctor_idcard'
);
PREPARE stmt FROM @add_doctor_idcard_uk_sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---------------------------------------------------------------------
-- 7. 校验：invalid_format 必须为 0，unique_count 必须等于 total
-- ---------------------------------------------------------------------
SELECT
    'patient' AS `role`,
    COUNT(*) AS `total`,
    COUNT(DISTINCT `id_card_no`) AS `unique_count`,
    SUM(CASE WHEN `id_card_no` NOT REGEXP '^1[0-9]{17}$' THEN 1 ELSE 0 END) AS `invalid_format`
FROM `patient`
UNION ALL
SELECT
    'doctor' AS `role`,
    COUNT(*) AS `total`,
    COUNT(DISTINCT `id_card_no`) AS `unique_count`,
    SUM(CASE WHEN `id_card_no` NOT REGEXP '^2[0-9]{17}$' THEN 1 ELSE 0 END) AS `invalid_format`
FROM `doctor`;

SELECT u.`phone` AS `account`, p.`patient_id`, p.`id_card_no`
FROM `patient` p
LEFT JOIN `sys_user` u
  ON u.`user_id` = p.`patient_id` AND u.`role_type` = 1
ORDER BY u.`phone`, p.`patient_id`
LIMIT 10;

SELECT u.`phone` AS `account`, d.`doctor_id`, d.`id_card_no`
FROM `doctor` d
LEFT JOIN `sys_user` u
  ON u.`user_id` = d.`doctor_id` AND u.`role_type` = 2
ORDER BY u.`phone`, d.`doctor_id`
LIMIT 10;
