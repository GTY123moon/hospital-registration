-- =====================================================================
-- appointment 唯一约束升级（一次性执行）
-- 背景：原 uk_appt_patient_slot(patient_id, slot_id) 要求同一患者同一号源
--       全局唯一，导致已取消的历史记录也挡住重新预约同一个号源。
-- 方案：改为生成列 active_slot_id——已取消记录置 NULL，有效预约保留 slot_id；
--       MySQL 唯一索引允许多个 NULL，历史记录保留且不再限制重约。
-- 适用：已按旧版 create_tables_reg.sql 初始化、且预约表已存在的数据库。
-- 新库直接执行 create_tables_reg.sql 即可，无需跑本脚本。
-- =====================================================================

USE hospital_registration;

ALTER TABLE appointment
    ADD COLUMN active_slot_id BIGINT GENERATED ALWAYS AS (
        CASE WHEN status = '已取消' THEN NULL ELSE slot_id END
    ) VIRTUAL,
    ADD UNIQUE KEY uk_appt_patient_active_slot (patient_id, active_slot_id),
    DROP INDEX uk_appt_patient_slot;

-- 核对：已取消记录 active_slot_id 应为 NULL，有效预约应为对应 slot_id
-- SELECT appointment_id, patient_id, slot_id, status, active_slot_id
-- FROM appointment ORDER BY appointment_id;
