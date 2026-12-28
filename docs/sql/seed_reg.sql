-- =====================================================================
-- 门诊预约挂号系统 · 演示种子数据（少量，便于本地联调登录与三端查看）
-- 前置：先执行 create_tables_reg.sql；本脚本可重复执行（先清空再灌入）
-- 密码为演示明文，统一 demo123456；生产环境须改为哈希存储。
-- =====================================================================

USE hospital_registration;
SET FOREIGN_KEY_CHECKS = 0;

TRUNCATE TABLE `pre_assessment`;
TRUNCATE TABLE `appointment`;
TRUNCATE TABLE `schedule_slot`;
TRUNCATE TABLE `doctor`;
TRUNCATE TABLE `patient`;
TRUNCATE TABLE `admin`;
TRUNCATE TABLE `operation_log`;
TRUNCATE TABLE `sys_user`;
TRUNCATE TABLE `department`;

-- 1. 科室表
INSERT INTO `department` (`dept_id`, `dept_name`, `alias`, `description`, `disease_keywords`, `status`) VALUES
(1, '消化内科', '胃肠科,消化内科', '胃肠、肝胆、消化系常见病诊治', '腹痛,腹泻,反酸,腹胀,恶心,便秘', 1),
(2, '骨科', '骨伤科', '骨折、关节、颈肩腰腿痛诊治', '腰痛,关节痛,扭伤,骨折,颈肩痛', 1),
(3, '神经内科', '神经科', '脑血管、头痛、头晕与睡眠问题', '头痛,头晕,失眠,肢体麻木,眩晕', 1);

-- 2. 用户表（1 管理员 / 2 患者 / 2 医生）
INSERT INTO `sys_user` (`user_id`, `name`, `phone`, `password`, `role_type`, `status`, `last_login`) VALUES
(1, '系统管理员', '40000000', 'demo123456', 0, 1, NULL),
(2, '王芳', '10000001', 'demo123456', 1, 1, NULL),
(3, '李强', '10000002', 'demo123456', 1, 1, NULL),
(4, '陈建国', '20000001', 'demo123456', 2, 1, NULL),
(5, '赵雪梅', '20000002', 'demo123456', 2, 1, NULL);

-- 3. 管理员表
INSERT INTO `admin` (`admin_id`, `account`, `created_at`) VALUES
(1, 'admin', '2026-12-28 09:00:00');

-- 4. 患者表
INSERT INTO `patient` (`patient_id`, `id_card_no`, `gender`, `age`, `allergy`, `address`, `medical_history`, `medical_no`, `created_at`) VALUES
(2, '120101199001011234', '男', 35, '青霉素过敏', '天津市南开区', '慢性胃炎', 'M00001', '2026-12-28 09:00:00'),
(3, '120101199202022345', '女', 33, NULL, '天津市和平区', '无', 'M00002', '2026-12-28 09:00:00');

-- 5. 医生表
INSERT INTO `doctor` (`doctor_id`, `dept_id`, `title`, `skill`, `work_status`, `gender`, `is_expert`) VALUES
(4, 1, '主任医师', '消化内科常见病、胃肠疾病', 1, '男', 1),
(5, 3, '副主任医师', '脑血管疾病、头痛头晕', 1, '女', 0);

-- 6. 排班号源表（日期按执行当天动态生成：明天 / 后天；booked_qty=0，剩余=总量）
INSERT INTO `schedule_slot` (`doctor_id`, `dept_id`, `work_date`, `period`, `reg_type`,
                             `total_quota`, `booked_qty`, `remaining_quota`, `fee`, `status`, `created_at`) VALUES
(4, 1, DATE_ADD(CURDATE(), INTERVAL 1 DAY), '上午', '专家', 20, 0, 20, 50.00, 1, NOW()),
(4, 1, DATE_ADD(CURDATE(), INTERVAL 1 DAY), '下午', '专家', 15, 0, 15, 50.00, 1, NOW()),
(5, 3, DATE_ADD(CURDATE(), INTERVAL 1 DAY), '上午', '普通', 30, 0, 30, 30.00, 1, NOW()),
(5, 3, DATE_ADD(CURDATE(), INTERVAL 2 DAY), '下午', '普通', 20, 0, 20, 30.00, 1, NOW());

SET FOREIGN_KEY_CHECKS = 1;
