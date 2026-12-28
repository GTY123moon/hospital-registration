-- 成员3 演示基础数据：6 位医生 + 10 位患者（账号密码统一 demo123456）
-- 由 docs/sql/gen_demo_data.py 生成，可重复执行；只动本文件列出的手机号

SET NAMES utf8mb4;

-- 1. 清理本轮演示账号（顺序满足外键 PROTECT）
DELETE pa FROM pre_assessment pa JOIN appointment a ON a.appointment_id = pa.appointment_id
  JOIN sys_user u ON u.user_id = a.doctor_id WHERE u.phone IN ('20000001', '20000002', '20000003', '20000004', '20000005', '20000006', '20000007', '20000008');
DELETE a FROM appointment a JOIN sys_user u ON u.user_id = a.doctor_id
  WHERE u.phone IN ('20000001', '20000002', '20000003', '20000004', '20000005', '20000006', '20000007', '20000008');
DELETE s FROM schedule_slot s JOIN sys_user u ON u.user_id = s.doctor_id
  WHERE u.phone IN ('20000001', '20000002', '20000003', '20000004', '20000005', '20000006', '20000007', '20000008');
DELETE d FROM doctor d JOIN sys_user u ON u.user_id = d.doctor_id
  WHERE u.phone IN ('20000003', '20000004', '20000005', '20000006', '20000007', '20000008', '10000003', '10000004', '10000005', '10000006', '10000007', '10000008', '10000009', '10000010', '10000011', '10000012');
DELETE p FROM patient p JOIN sys_user u ON u.user_id = p.patient_id
  WHERE u.phone IN ('20000003', '20000004', '20000005', '20000006', '20000007', '20000008', '10000003', '10000004', '10000005', '10000006', '10000007', '10000008', '10000009', '10000010', '10000011', '10000012');
DELETE FROM sys_user WHERE phone IN ('20000003', '20000004', '20000005', '20000006', '20000007', '20000008', '10000003', '10000004', '10000005', '10000006', '10000007', '10000008', '10000009', '10000010', '10000011', '10000012');

-- 2. 演示医生（工作账号 20000003–20000008；is_expert 1=专家 0=普通）
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('周慧敏', '20000003', 'demo123456', 2, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) VALUES (@uid, 1, '主治医师', '慢性胃炎、幽门螺杆菌感染、消化不良', 1, '女', 0);
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('高志远', '20000004', 'demo123456', 2, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) VALUES (@uid, 1, '住院医师', '消化道溃疡、肝胆常见病', 1, '男', 0);
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('李国强', '20000005', 'demo123456', 2, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) VALUES (@uid, 2, '主任医师', '腰椎间盘突出、骨折复位、关节置换', 1, '男', 1);
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('孙倩', '20000006', 'demo123456', 2, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) VALUES (@uid, 2, '主治医师', '颈肩腰腿痛、运动损伤、骨质疏松', 1, '女', 0);
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('吴海东', '20000007', 'demo123456', 2, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) VALUES (@uid, 3, '主任医师', '脑卒中、癫痫、帕金森病', 1, '男', 1);
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('何静', '20000008', 'demo123456', 2, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) VALUES (@uid, 3, '主治医师', '失眠、偏头痛、面神经炎', 1, '女', 0);

-- 3. 演示患者（手机号 10000003–10000012，病历号 M00003–M00012）
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('张伟', '10000003', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101198805063311', '男', 37, NULL, '天津市河西区友谊路', '高血压 3 年', 'M00003', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('刘洋', '10000004', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101199511124522', '男', 31, '磺胺类过敏', '天津市红桥区西青道', NULL, 'M00004', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('陈静', '10000005', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101196704238643', '女', 59, NULL, '天津市南开区鞍山西道', '2 型糖尿病、高脂血症', 'M00005', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('杨帆', '10000006', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101200102157754', '女', 25, '花粉过敏', '天津市和平区南京路', '过敏性鼻炎', 'M00006', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('赵敏', '10000007', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101197809308865', '女', 47, NULL, '天津市河东区中山门', '甲状腺结节', 'M00007', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('孙浩', '10000008', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101199307219976', '男', 33, NULL, '天津市北辰区京津公路', '慢性乙型肝炎病毒携带', 'M00008', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('周雪', '10000009', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101199912040327', '女', 27, '青霉素过敏', '天津市西青区宾水西道', NULL, 'M00009', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('马超', '10000010', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101195806141438', '男', 68, NULL, '天津市河北区金钟河大街', '冠心病、心房颤动', 'M00010', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('郭婷', '10000011', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101198402270549', '女', 42, '海鲜过敏', '天津市南开区卫津路', '偏头痛十余年', 'M00011', NOW());
INSERT INTO sys_user (name, phone, password, role_type, status) VALUES ('林峰', '10000012', 'demo123456', 1, 1);
SET @uid = LAST_INSERT_ID();
INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, medical_history, medical_no, created_at) VALUES (@uid, '120101200405039150', '男', 22, NULL, '天津市津南区海河教育园', NULL, 'M00012', NOW());

-- 4. 自查：应返回 6 与 10
SELECT COUNT(*) FROM sys_user WHERE phone BETWEEN '20000003' AND '20000008';
SELECT COUNT(*) FROM sys_user WHERE phone BETWEEN '10000003' AND '10000012';
