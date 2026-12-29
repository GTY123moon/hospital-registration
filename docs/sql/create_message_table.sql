-- ============================================================================
-- 系统消息表（站内通知）
-- 用途：管理端停诊 / 恢复出诊、管理员代取消 / 代改约等动作，向当事医生与患者
--       推送一条站内消息，医生端与患者端「消息」页统一展示并弹窗提醒。
-- 口径：只追加不修改业务数据；is_read 由接收人打开消息页或确认弹窗时置 1。
-- 可重复执行（IF NOT EXISTS），不影响既有表与数据。
-- ============================================================================

CREATE TABLE IF NOT EXISTS `sys_message` (
  `message_id` BIGINT       NOT NULL AUTO_INCREMENT COMMENT '消息号',
  `user_id`    BIGINT       NOT NULL COMMENT '接收人，对应 sys_user.user_id',
  `role_type`  SMALLINT     NOT NULL DEFAULT 1 COMMENT '接收人角色：0管理员 1患者 2医生',
  `category`   VARCHAR(20)  NOT NULL DEFAULT '系统通知' COMMENT '消息分类：停诊通知/恢复出诊/取消通知/改约通知',
  `title`      VARCHAR(100) NOT NULL COMMENT '消息标题',
  `content`    VARCHAR(500) NOT NULL COMMENT '消息正文',
  `ref_type`   VARCHAR(20)  DEFAULT NULL COMMENT '关联对象类型：slot/appointment',
  `ref_id`     BIGINT       DEFAULT NULL COMMENT '关联对象主键',
  `is_read`    TINYINT      NOT NULL DEFAULT 0 COMMENT '是否已读：0未读 1已读',
  `created_at` DATETIME     NOT NULL COMMENT '生成时间',
  PRIMARY KEY (`message_id`),
  KEY `idx_message_user` (`user_id`, `is_read`, `message_id`),
  KEY `idx_message_ref` (`ref_type`, `ref_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='站内消息：停诊、恢复出诊、取消与改约通知';
