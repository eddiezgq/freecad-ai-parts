-- 元件状态加 design：问渠自研设计件，尺寸按设计规则、能力按计算，未经实物验证（ADR-0218 第 3 节，S2a）
ALTER TABLE components DROP CONSTRAINT IF EXISTS components_status_check;
ALTER TABLE components ADD CONSTRAINT components_status_check CHECK (status IN ('active', 'discontinued', 'design'));
