-- =====================================================================
-- 身份证号患者/医生跨表唯一约束（2026-12-29）
-- 库：hospital_registration
--
-- 背景：patient.uk_patient_idcard 与 doctor.uk_doctor_idcard 只能保证
--       同一张表内不重复，无法阻止同一个身份证同时登记为患者和医生。
-- 方案：用 BEFORE INSERT/UPDATE 触发器做跨表校验。
--       同表唯一性仍由原有唯一索引负责；医生 NULL 身份证允许多条。
-- 特性：幂等，可重复执行；不删除业务数据。
-- 注意：执行前请确认不存在医患共用身份证：
--       SELECT p.id_card_no
--       FROM patient p JOIN doctor d ON d.id_card_no = p.id_card_no;
-- =====================================================================

USE `hospital_registration`;

DROP TRIGGER IF EXISTS `trg_patient_idcard_unique_bi`;
DROP TRIGGER IF EXISTS `trg_patient_idcard_unique_bu`;
DROP TRIGGER IF EXISTS `trg_doctor_idcard_unique_bi`;
DROP TRIGGER IF EXISTS `trg_doctor_idcard_unique_bu`;

DELIMITER $$

CREATE TRIGGER `trg_patient_idcard_unique_bi`
BEFORE INSERT ON `patient`
FOR EACH ROW
BEGIN
    IF NEW.`id_card_no` IS NOT NULL
       AND EXISTS (SELECT 1 FROM `doctor` d
                   WHERE d.`id_card_no` = NEW.`id_card_no`) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = '该身份证号已登记为医生账号，不能重复登记为患者';
    END IF;
END$$

CREATE TRIGGER `trg_patient_idcard_unique_bu`
BEFORE UPDATE ON `patient`
FOR EACH ROW
BEGIN
    IF NEW.`id_card_no` IS NOT NULL
       AND NOT (NEW.`id_card_no` <=> OLD.`id_card_no`)
       AND EXISTS (SELECT 1 FROM `doctor` d
                   WHERE d.`id_card_no` = NEW.`id_card_no`) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = '该身份证号已登记为医生账号，不能重复登记为患者';
    END IF;
END$$

CREATE TRIGGER `trg_doctor_idcard_unique_bi`
BEFORE INSERT ON `doctor`
FOR EACH ROW
BEGIN
    IF NEW.`id_card_no` IS NOT NULL
       AND EXISTS (SELECT 1 FROM `patient` p
                   WHERE p.`id_card_no` = NEW.`id_card_no`) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = '该身份证号已登记为患者账号，不能重复登记为医生';
    END IF;
END$$

CREATE TRIGGER `trg_doctor_idcard_unique_bu`
BEFORE UPDATE ON `doctor`
FOR EACH ROW
BEGIN
    IF NEW.`id_card_no` IS NOT NULL
       AND NOT (NEW.`id_card_no` <=> OLD.`id_card_no`)
       AND EXISTS (SELECT 1 FROM `patient` p
                   WHERE p.`id_card_no` = NEW.`id_card_no`) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = '该身份证号已登记为患者账号，不能重复登记为医生';
    END IF;
END$$

DELIMITER ;

-- 校验触发器数量应为 4。
SELECT TRIGGER_NAME, EVENT_MANIPULATION, EVENT_OBJECT_TABLE
FROM information_schema.TRIGGERS
WHERE TRIGGER_SCHEMA = DATABASE()
  AND TRIGGER_NAME IN (
      'trg_patient_idcard_unique_bi',
      'trg_patient_idcard_unique_bu',
      'trg_doctor_idcard_unique_bi',
      'trg_doctor_idcard_unique_bu'
  )
ORDER BY EVENT_OBJECT_TABLE, EVENT_MANIPULATION, TRIGGER_NAME;
