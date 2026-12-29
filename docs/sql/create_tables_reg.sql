-- =====================================================================
-- 门诊预约挂号系统 · 建库建表脚本（新挂号项目口径）
-- 数据库：hospital_registration（utf8mb4 / utf8mb4_general_ci）
-- 说明：共 9 张表——5 张复用旧模型改造（sys_user/patient/doctor/admin/operation_log），
--       4 张新增（department/schedule_slot/appointment/pre_assessment）。
--       本脚本只建表结构；少量演示账号与科室/医生种子见 seed_reg.sql。
-- =====================================================================

DROP DATABASE IF EXISTS hospital_registration;
CREATE DATABASE hospital_registration
    DEFAULT CHARACTER SET utf8mb4
    DEFAULT COLLATE utf8mb4_general_ci;

USE hospital_registration;

SET FOREIGN_KEY_CHECKS = 0;


-- ---------------------------------------------------------------------
-- 1. 科室表 `department`（新增）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `department`;
CREATE TABLE `department` (
    `dept_id` bigint NOT NULL AUTO_INCREMENT COMMENT '科室编号',
    `dept_name` varchar(50) NOT NULL COMMENT '科室名称',
    `alias` varchar(200) DEFAULT NULL COMMENT '别名同义词，逗号分隔（如 胃肠科,消化内科）',
    `description` varchar(255) DEFAULT NULL COMMENT '科室简介/擅长方向',
    `disease_keywords` varchar(500) DEFAULT NULL COMMENT '疾病关键词，供 AI 科室召回',
    `status` tinyint NOT NULL DEFAULT '1' COMMENT '状态：1=正常，0=停诊',
    `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    PRIMARY KEY (`dept_id`),
    UNIQUE KEY `uk_dept_name` (`dept_name`),
    CONSTRAINT `chk_dept_status` CHECK ((`status` in (0,1)))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='科室表';


-- ---------------------------------------------------------------------
-- 2. 用户表 `sys_user`（复用改造；角色：0管理员 1患者 2医生，不含药师）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `sys_user`;
CREATE TABLE `sys_user` (
    `user_id` bigint NOT NULL AUTO_INCREMENT COMMENT '用户ID',
    `name` varchar(100) NOT NULL COMMENT '姓名',
    `phone` varchar(11) NOT NULL COMMENT '手机号（唯一登录账号）',
    `password` varchar(200) NOT NULL COMMENT 'Django PBKDF2 密码哈希，不存明文',
    `role_type` smallint NOT NULL COMMENT '角色类型：0=管理员，1=患者，2=医生',
    `status` tinyint NOT NULL DEFAULT '1' COMMENT '帐号状态：0=停用，1=启用',
    `last_login` datetime DEFAULT NULL COMMENT '最近登录时间',
    PRIMARY KEY (`user_id`),
    UNIQUE KEY `uk_sys_user_phone` (`phone`),
    KEY `idx_sys_user_role` (`role_type`),
    CONSTRAINT `chk_sys_user_role` CHECK ((`role_type` in (0,1,2))),
    CONSTRAINT `chk_sys_user_status` CHECK ((`status` in (0,1)))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='用户表';


-- ---------------------------------------------------------------------
-- 3. 管理员表 `admin`（复用；与 sys_user 共享主键）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `admin`;
CREATE TABLE `admin` (
    `admin_id` bigint NOT NULL COMMENT '管理员ID，关联 sys_user.user_id',
    `account` varchar(50) NOT NULL COMMENT '登录账号',
    `created_at` datetime NOT NULL COMMENT '创建时间',
    PRIMARY KEY (`admin_id`),
    UNIQUE KEY `uk_admin_account` (`account`),
    CONSTRAINT `fk_admin_user` FOREIGN KEY (`admin_id`) REFERENCES `sys_user` (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='管理员信息表';


-- ---------------------------------------------------------------------
-- 4. 患者表 `patient`（复用改造；与 sys_user 共享主键）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `patient`;
CREATE TABLE `patient` (
    `patient_id` bigint NOT NULL COMMENT '患者ID，关联 sys_user.user_id',
    `id_card_no` varchar(18) NOT NULL COMMENT '身份证号（课设演示数据为1开头顺序号）',
    `gender` varchar(20) DEFAULT NULL COMMENT '性别：男/女/其他',
    `age` int DEFAULT NULL COMMENT '年龄：0 ≤ age ≤ 200',
    `allergy` varchar(500) DEFAULT NULL COMMENT '过敏史',
    `address` varchar(200) DEFAULT NULL COMMENT '联系地址',
    `medical_history` varchar(500) DEFAULT NULL COMMENT '既往病史/慢性病症',
    `medical_no` varchar(30) NOT NULL COMMENT '病历号',
    `created_at` datetime NOT NULL COMMENT '注册时间',
    PRIMARY KEY (`patient_id`),
    UNIQUE KEY `uk_patient_idcard` (`id_card_no`),
    UNIQUE KEY `uk_patient_medical` (`medical_no`),
    CONSTRAINT `fk_patient_user` FOREIGN KEY (`patient_id`) REFERENCES `sys_user` (`user_id`),
    CONSTRAINT `chk_patient_age` CHECK (((`age` is null) or (`age` between 0 and 200)))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='患者信息表';


-- ---------------------------------------------------------------------
-- 5. 医生表 `doctor`（复用改造；科室改为外键关联 department）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `doctor`;
CREATE TABLE `doctor` (
    `doctor_id` bigint NOT NULL COMMENT '医生ID，关联 sys_user.user_id',
    `id_card_no` varchar(18) DEFAULT NULL COMMENT '身份证号（课设演示数据为1/2开头顺序号）',
    `dept_id` bigint NOT NULL COMMENT '所属科室，关联 department',
    `title` varchar(50) DEFAULT NULL COMMENT '职称：主任医师/副主任医师/主治医师/住院医师',
    `skill` varchar(200) DEFAULT NULL COMMENT '擅长方向简介',
    `work_status` smallint NOT NULL DEFAULT '0' COMMENT '在岗状态：0=离线，1=在线，2=忙碌',
    `gender` varchar(20) DEFAULT NULL COMMENT '性别：男/女/其他',
    `is_expert` tinyint NOT NULL DEFAULT '0' COMMENT '是否专家：0=普通，1=专家',
    `audit_status` varchar(10) NOT NULL DEFAULT '已通过' COMMENT '注册审核状态：待审核/已通过/已驳回',
    `audit_note` varchar(200) DEFAULT NULL COMMENT '管理员驳回理由',
    PRIMARY KEY (`doctor_id`),
    UNIQUE KEY `uk_doctor_idcard` (`id_card_no`),
    KEY `idx_doctor_dept` (`dept_id`),
    CONSTRAINT `fk_doctor_user` FOREIGN KEY (`doctor_id`) REFERENCES `sys_user` (`user_id`),
    CONSTRAINT `fk_doctor_dept` FOREIGN KEY (`dept_id`) REFERENCES `department` (`dept_id`),
    CONSTRAINT `chk_doctor_status` CHECK ((`work_status` in (0,1,2))),
    CONSTRAINT `chk_doctor_expert` CHECK ((`is_expert` in (0,1))),
    CONSTRAINT `chk_doctor_audit` CHECK ((`audit_status` in ('待审核','已通过','已驳回')))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='医生信息表';


-- ---------------------------------------------------------------------
-- 6. 号源时段表 `schedule_slot`（新增：医生-日期-时段的号源）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `schedule_slot`;
CREATE TABLE `schedule_slot` (
    `slot_id` bigint NOT NULL AUTO_INCREMENT COMMENT '号源编号',
    `doctor_id` bigint NOT NULL COMMENT '医生ID，关联 doctor',
    `dept_id` bigint NOT NULL COMMENT '科室ID，关联 department（冗余便于查询）',
    `work_date` date NOT NULL COMMENT '出诊日期',
    `period` varchar(20) NOT NULL COMMENT '时段（上午/下午或 HH:MM-HH:MM）',
    `reg_type` enum('普通','专家') NOT NULL DEFAULT '普通' COMMENT '号别',
    `total_quota` int NOT NULL COMMENT '总号源数',
    `booked_qty` int NOT NULL DEFAULT '0' COMMENT '已约号源数',
    `remaining_quota` int NOT NULL COMMENT '剩余号源数',
    `fee` decimal(8,2) NOT NULL DEFAULT '0.00' COMMENT '挂号费',
    `status` tinyint NOT NULL DEFAULT '1' COMMENT '状态：1=可约，0=停诊',
    `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    PRIMARY KEY (`slot_id`),
    UNIQUE KEY `uk_slot_doctor` (`doctor_id`,`work_date`,`period`),
    KEY `idx_slot_date` (`work_date`,`period`,`status`),
    KEY `idx_slot_dept` (`dept_id`),
    CONSTRAINT `fk_slot_doctor` FOREIGN KEY (`doctor_id`) REFERENCES `doctor` (`doctor_id`),
    CONSTRAINT `fk_slot_dept` FOREIGN KEY (`dept_id`) REFERENCES `department` (`dept_id`),
    CONSTRAINT `chk_slot_quota` CHECK ((`total_quota` > 0 and `booked_qty` >= 0 and `remaining_quota` between 0 and `total_quota`)),
    CONSTRAINT `chk_slot_fee` CHECK ((`fee` >= 0)),
    CONSTRAINT `chk_slot_status` CHECK ((`status` in (0,1)))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='号源时段表';


-- ---------------------------------------------------------------------
-- 7. 预约单表 `appointment`（新增：挂号记录与状态流转）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `appointment`;
CREATE TABLE `appointment` (
    `appointment_id` bigint NOT NULL AUTO_INCREMENT COMMENT '预约单ID',
    `order_no` varchar(32) NOT NULL COMMENT '挂号单号',
    `patient_id` bigint NOT NULL COMMENT '患者ID，关联 patient',
    `doctor_id` bigint NOT NULL COMMENT '医生ID，关联 doctor',
    `dept_id` bigint NOT NULL COMMENT '科室ID，关联 department',
    `slot_id` bigint NOT NULL COMMENT '号源时段ID，关联 schedule_slot',
    `visit_date` date NOT NULL COMMENT '就诊日期（快照）',
    `period` varchar(20) NOT NULL COMMENT '时段快照（上午/下午或 HH:MM-HH:MM）',
    `reg_type` enum('普通','专家') NOT NULL COMMENT '号别（快照）',
    `queue_no` int DEFAULT NULL COMMENT '就诊序号',
    `fee` decimal(8,2) NOT NULL DEFAULT '0.00' COMMENT '挂号费（快照）',
    `status` enum('预约','已取号','已就诊','已取消','爽约') NOT NULL DEFAULT '预约' COMMENT '预约状态',
    `cancel_time` datetime DEFAULT NULL COMMENT '取消时间',
    `checkin_time` datetime DEFAULT NULL COMMENT '扫码自助取号时间',
    `patient_deleted_at` datetime DEFAULT NULL COMMENT '患者端逻辑删除/隐藏时间；管理员与医生侧保留',
    `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '挂号时间',
    `active_slot_id` bigint GENERATED ALWAYS AS (
        CASE WHEN `status` IN ('预约', '已取号') THEN `slot_id` ELSE NULL END
    ) VIRTUAL COMMENT '未结束预约对应的号源；已就诊/已取消/爽约置空，供唯一约束使用',
    PRIMARY KEY (`appointment_id`),
    UNIQUE KEY `uk_appt_order` (`order_no`),
    UNIQUE KEY `uk_appt_patient_active_slot` (`patient_id`,`active_slot_id`),
    KEY `idx_appt_visit` (`visit_date`,`status`),
    KEY `idx_appt_patient` (`patient_id`),
    KEY `idx_appt_patient_visible` (`patient_id`,`patient_deleted_at`),
    KEY `idx_appt_doctor` (`doctor_id`),
    KEY `idx_appt_slot` (`slot_id`),
    CONSTRAINT `fk_appt_patient` FOREIGN KEY (`patient_id`) REFERENCES `patient` (`patient_id`),
    CONSTRAINT `fk_appt_doctor` FOREIGN KEY (`doctor_id`) REFERENCES `doctor` (`doctor_id`),
    CONSTRAINT `fk_appt_dept` FOREIGN KEY (`dept_id`) REFERENCES `department` (`dept_id`),
    CONSTRAINT `fk_appt_slot` FOREIGN KEY (`slot_id`) REFERENCES `schedule_slot` (`slot_id`),
    CONSTRAINT `chk_appt_fee` CHECK ((`fee` >= 0))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='预约单表';


-- ---------------------------------------------------------------------
-- 8. 预问诊表 `pre_assessment`（新增：AI 结构化病史，关联预约单）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `pre_assessment`;
CREATE TABLE `pre_assessment` (
    `pre_id` bigint NOT NULL AUTO_INCREMENT COMMENT '预问诊ID',
    `appointment_id` bigint NOT NULL COMMENT '预约单ID，关联 appointment',
    `chief_complaint` text COMMENT '患者主诉',
    `present_illness` text COMMENT '现病史',
    `allergy_history` text COMMENT '过敏史',
    `past_history` text COMMENT '既往史',
    `matched_dept` varchar(100) DEFAULT NULL COMMENT 'AI 推荐科室',
    `risk_level` varchar(20) NOT NULL DEFAULT '中低危' COMMENT '风险等级：高危/中低危',
    `ai_summary` text COMMENT 'AI 结构化病史摘要（仅供参考）',
    `structured_report` text COMMENT '结构化预问诊报告',
    `review_result` varchar(20) DEFAULT NULL COMMENT '医生复核结果：已采纳/已修正/已否决',
    `review_comment` text COMMENT '复核意见',
    `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '生成时间',
    PRIMARY KEY (`pre_id`),
    UNIQUE KEY `uk_pre_appt` (`appointment_id`),
    KEY `idx_pre_risk` (`risk_level`),
    CONSTRAINT `fk_pre_appt` FOREIGN KEY (`appointment_id`) REFERENCES `appointment` (`appointment_id`),
    CONSTRAINT `chk_pre_risk` CHECK ((`risk_level` in ('高危','中低危'))),
    CONSTRAINT `chk_pre_review` CHECK (((`review_result` is null) or (`review_result` in ('已采纳','已修正','已否决'))))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='AI预问诊表';


-- ---------------------------------------------------------------------
-- 9. 操作日志表 `operation_log`（复用；关键动作留痕）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `operation_log`;
CREATE TABLE `operation_log` (
    `log_id` bigint NOT NULL AUTO_INCREMENT COMMENT '日志ID',
    `operator_id` bigint NOT NULL COMMENT '操作人ID，关联 sys_user',
    `operator_type` varchar(20) NOT NULL COMMENT '操作人类型：患者/医生/管理员',
    `action` varchar(20) NOT NULL COMMENT '操作动作：登录/挂号/改约/取消/排班等',
    `target_type` varchar(20) DEFAULT NULL COMMENT '目标类型：appointment/slot/dept 等',
    `target_id` bigint DEFAULT NULL COMMENT '目标记录ID',
    `created_at` datetime NOT NULL COMMENT '操作时间',
    PRIMARY KEY (`log_id`),
    KEY `idx_log_action` (`action`),
    KEY `idx_log_target` (`target_type`),
    KEY `idx_log_time` (`created_at`),
    KEY `fk_log_operator` (`operator_id`),
    CONSTRAINT `fk_log_operator` FOREIGN KEY (`operator_id`) REFERENCES `sys_user` (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='操作日志表';


-- ---------------------------------------------------------------------
-- 10. 站内消息表 `sys_message`（停诊 / 恢复出诊 / 取消与改约通知）
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS `sys_message`;
CREATE TABLE `sys_message` (
    `message_id` bigint NOT NULL AUTO_INCREMENT COMMENT '消息ID',
    `user_id` bigint NOT NULL COMMENT '接收人ID，关联 sys_user',
    `role_type` smallint NOT NULL DEFAULT 1 COMMENT '接收人角色：0管理员 1患者 2医生',
    `category` varchar(20) NOT NULL DEFAULT '系统通知' COMMENT '消息分类：停诊通知/恢复出诊/取消通知/改约通知',
    `title` varchar(100) NOT NULL COMMENT '消息标题',
    `content` varchar(500) NOT NULL COMMENT '消息正文',
    `ref_type` varchar(20) DEFAULT NULL COMMENT '关联类型：slot/appointment',
    `ref_id` bigint DEFAULT NULL COMMENT '关联记录ID',
    `is_read` tinyint NOT NULL DEFAULT 0 COMMENT '是否已读：0未读 1已读',
    `created_at` datetime NOT NULL COMMENT '生成时间',
    PRIMARY KEY (`message_id`),
    KEY `idx_message_user` (`user_id`, `is_read`, `message_id`),
    KEY `idx_message_ref` (`ref_type`, `ref_id`),
    CONSTRAINT `fk_message_user` FOREIGN KEY (`user_id`) REFERENCES `sys_user` (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='站内消息表';


SET FOREIGN_KEY_CHECKS = 1;

-- ---------------------------------------------------------------------
-- 11. 身份证号患者/医生跨表唯一触发器
--     同表唯一由 uk_patient_idcard / uk_doctor_idcard 保证；
--     触发器额外阻止同一身份证分别登记到患者表和医生表。
-- ---------------------------------------------------------------------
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
