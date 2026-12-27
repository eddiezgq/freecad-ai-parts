// 企业功能的提议在 ERPNext 里怎么执行（本仓库 ADR-0068，M19）。共有的 lib/erp.js 有这个文件就把这里的动作登记上；
// 问渠仓库没有它。每个动作以 ERP 实例为 this 调用：(preview, { out, created, opt })，往 out 放发回总线的 erp.doc、
// 往 created 记建了什么。
'use strict';

// 刀具管理（本仓库 ADR-0323）：刀具库、车间在用、修磨三个仓；物料组“刀具 Tooling”。没有的第一次用时建
const TOOL_WH = { crib: '刀具库 Tool crib', use: '刀具在用 Tools in use', regrind: '刀具修磨 Tool regrind' };
const TOOL_GROUP = '刀具 Tooling';

async function toolSetup(erp, WH, item) {
  const company = await erp.getCompany();
  const raw = (await erp.list('Warehouse', [['name', '=', WH.raw]], ['name', 'parent_warehouse']))[0] || {};
  const wh = {};
  for (const [k, base] of Object.entries(TOOL_WH)) {      // 按仓库名找（ERPNext 的仓库编号是“名称 - 公司缩写”）
    const have = (await erp.list('Warehouse', [['warehouse_name', '=', base], ['company', '=', company]], ['name']))[0];
    wh[k] = have ? have.name : (await erp.insert('Warehouse', { warehouse_name: base, company,
      ...(raw.parent_warehouse ? { parent_warehouse: raw.parent_warehouse } : {}) })).name;
  }
  let grp = (await erp.list('Item Group', [['item_group_name', '=', TOOL_GROUP]], ['name']))[0];
  if (!grp) {
    const root = (await erp.list('Item Group', [['is_group', '=', 1]], ['name'], { limit: 1 }))[0];
    grp = await erp.insert('Item Group', { item_group_name: TOOL_GROUP, is_group: 0, ...(root ? { parent_item_group: root.name } : {}) });
  }
  let made = null;
  if (item && !(await erp.list('Item', [['name', '=', item.item_code]], ['name'])).length) {
    made = await erp.insert('Item', { item_code: item.item_code, item_name: item.item_name, item_group: grp.name,
      stock_uom: item.uom || 'Nos', is_stock_item: 1, description: item.item_name,
      ...(item.price != null ? { standard_rate: item.price, valuation_rate: item.price } : {}) });
  }
  return { company, wh, made, group: grp.name };
}

module.exports = ({ WH }) => ({
  // ADR-0323：刀具库存移动（入库、领用、归还、报废、送修磨、修磨回来、盘点）→ ERPNext 库存移动单；物料没有先建
  async tool_move(pv, { out, created, opt }) {
    const { company, wh, made } = await toolSetup(this, WH, pv.item);
    if (made) {
      out.push(this.doc('Item', made, 'created', opt));
      created.push(['Item', made.name]);
    }
    const row = { item_code: pv.item.item_code, qty: pv.qty, uom: pv.item.uom || 'Nos', stock_uom: pv.item.uom || 'Nos', conversion_factor: 1,
      ...(pv.from ? { s_warehouse: wh[pv.from] } : {}), ...(pv.to ? { t_warehouse: wh[pv.to] } : {}),
      ...(!pv.from ? (pv.item.price != null ? { basic_rate: pv.item.price } : { allow_zero_valuation_rate: 1 }) : {}) };
    const purpose = !pv.from ? 'Material Receipt' : (!pv.to ? 'Material Issue' : 'Material Transfer');
    const se = await this.insert('Stock Entry', { stock_entry_type: purpose, purpose, company, docstatus: 1,
      remarks: `问渠刀具管理 · ${pv.kind}${pv.note ? ' · ' + pv.note : ''}`, items: [row] });
    out.push(this.doc('Stock Entry', se, 'submitted', opt));
    created.push(['Stock Entry', se.name]);
  },

  // ADR-0323：刀具补货 → 请购单（到刀具库），人确认后才到这里
  async tool_reorder(pv, { out, created, opt }) {
    const { company, wh } = await toolSetup(this, WH, null);
    for (const r of pv.items) {
      const { made } = await toolSetup(this, WH, { item_code: r.item_code, item_name: r.name, uom: r.uom, price: r.price });
      if (made) created.push(['Item', made.name]);
    }
    const today = new Date().toISOString().slice(0, 10);
    const mr = await this.insert('Material Request', { material_request_type: 'Purchase', company, transaction_date: today,
      schedule_date: today, docstatus: 1, items: pv.items.map((r) => ({ item_code: r.item_code, qty: r.qty, schedule_date: today,
        warehouse: wh.crib, uom: r.uom || 'Nos' })) });
    out.push(this.doc('Material Request', mr, 'submitted', opt));
    created.push(['Material Request', mr.name]);
  },

  // 本仓库 ADR-0061：FreeCAD 方案转为生产物料——建供应商、物料、BOM（自下而上）；已有的不重建（BOM 按方案版本，ADR-0062）
  async cad_to_erp(pv, { out, created, opt }) {
    const company = await this.getCompany();
    for (const sp of pv.suppliers || []) {
      if (!(await this.list('Supplier', [['name', '=', sp.name]], ['name'])).length) {
        const doc = await this.insert('Supplier', { supplier_name: sp.name, supplier_group: sp.supplier_group,
          supplier_type: 'Company' });
        created.push(['Supplier', doc.name]);
      }
    }
    for (const it of pv.items || []) {
      if ((await this.list('Item', [['name', '=', it.item_code]], ['name'])).length) continue;
      const doc = await this.insert('Item', { item_code: it.item_code, item_name: it.item_name, item_group: it.item_group,
        stock_uom: it.uom, is_stock_item: 1, include_item_in_manufacturing: 1, description: it.description || it.item_name,
        ...(it.price != null ? { standard_rate: it.price } : {}) });
      out.push(this.doc('Item', doc, 'created', opt));
      created.push(['Item', doc.name]);
    }
    // ADR-0062：BOM 按“产品 + 方案版本”识别（写在说明里）——同一版本不重建；新版本设为默认，ERPNext 自动撤下旧的默认
    const tag = `FreeCAD AI Parts 方案 ${pv.design} 第 ${pv.revision} 版`;
    for (const b of pv.boms || []) {
      if ((await this.list('BOM', [['item', '=', b.item], ['description', '=', tag], ['docstatus', '=', 1]], ['name'])).length) continue;
      const ops = (pv.routings[b.routing] || []).map(([op, mins], i) => ({ operation: op, workstation: pv.operations[op],
        time_in_mins: Number(mins), sequence_id: i + 1 }));
      const doc = await this.insert('BOM', { item: b.item, quantity: 1, company, is_active: 1, is_default: 1,
        description: tag, with_operations: 1, inspection_required: 0, docstatus: 1,
        items: b.items.map(([c, q]) => ({ item_code: c, qty: Number(q) })), operations: ops });
      out.push(this.doc('BOM', doc, 'submitted', opt));
      created.push(['BOM', doc.name]);
    }
    if (!out.length) out.push(this.doc('Item', { name: pv.code, item_code: pv.code }, 'snapshot', opt));
  },

  // 演示：供应商送货到原材料库（ERPNext 物料收货单）
  async material_receipt(pv, { out, created, opt }) {
    const company = await this.getCompany();
    const se = await this.insert('Stock Entry', { stock_entry_type: 'Material Receipt', purpose: 'Material Receipt', company,
      docstatus: 1, items: pv.items.map((r) => ({ item_code: r.item_code, qty: r.qty, uom: r.uom, stock_uom: r.uom,
        conversion_factor: 1, t_warehouse: WH.raw })) });
    out.push(this.doc('Stock Entry', se, 'submitted', opt));
    created.push(['Stock Entry', se.name]);
  },
});
