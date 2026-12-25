<!-- 刀具管理（本仓库 ADR-0319 第一期）：库存、流水、刀具组装、刀具个体（扫码）、导入导出。企业页面，手机宽度可用 -->
<template>
  <div class="page">
    <div class="page-title"><h1>{{ $t('刀具管理') }}</h1>
      <span class="muted">{{ $t('刀具零件、库存流水（入库、领用、归还、报废、修磨、盘点）、补货请购、刀具组装与个体；接 ERP 时每笔流水自动生成库存移动单') }}</span>
      <span class="tabs" role="tablist"><button v-for="(l, k) in TABS" :key="k" type="button" role="tab" :class="{ on: tab === k }" @click="tab = k">{{ $t(l) }}</button></span></div>
    <div v-if="err" class="err">{{ err }}</div>
    <div v-if="msg" class="ok small">{{ msg }}</div>

    <section v-if="o" class="kpis">
      <div class="card k"><span class="small muted">{{ $t('刀具零件') }}</span><b>{{ o.components.length }}</b><span class="small muted">{{ $t('种') }}</span></div>
      <div class="card k"><span class="small muted">{{ $t('库存金额') }}</span><b>{{ money(o.value) }}</b>
        <span v-if="o.unpriced.length" class="small muted">{{ $t('{a} 种没填单价，不计', { a: o.unpriced.length }) }}</span></div>
      <div class="card k"><span class="small muted">{{ $t('低于最低库存') }}</span><b :class="{ bad: o.reorder.length }">{{ o.reorder.length }}</b>
        <button v-if="o.reorder.length" class="btn sm primary" type="button" @click="reorder">{{ $t('起草补货请购') }}</button>
        <span v-if="o.min_unset.length" class="small muted">{{ $t('{a} 种没填最低库存，不提醒', { a: o.min_unset.length }) }}</span></div>
      <div class="card k"><span class="small muted">{{ $t('在机床上的刀') }}</span><b>{{ o.instances.filter((i) => i.state === 'machine').length }}</b>
        <span class="small muted">{{ $t('修磨中 {a}', { a: o.instances.filter((i) => i.state === 'regrind').length }) }}</span></div>
    </section>

    <!-- ① 库存 -->
    <div v-if="o && tab === 'stock'" class="row">
      <section class="card grow">
        <div class="field-row">
          <select v-model="kind"><option value="">{{ $t('全部种类') }}</option><option v-for="(n, k) in o.kinds" :key="k" :value="k">{{ $t(n) }}</option></select>
          <input v-model="q" type="search" :placeholder="$t('编码、名称、规格、库位')">
          <button class="btn" type="button" @click="edit({ kind: 'insert', uom: 'Nos' })">{{ $t('新建刀具零件') }}</button>
        </div>
        <div v-if="!shown.length" class="empty">{{ $t('还没有刀具零件：新建，或在“导入导出”页从问渠CAM 刀具库导入') }}</div>
        <table v-else class="t small">
          <thead><tr><th>{{ $t('物料编码') }}</th><th>{{ $t('名称') }}</th><th>{{ $t('种类') }}</th><th>{{ $t('库位') }}</th>
            <th class="num">{{ $t('刀具库') }}</th><th class="num">{{ $t('在用') }}</th><th class="num">{{ $t('修磨') }}</th><th class="num">{{ $t('最低') }}</th><th class="num">{{ $t('单价') }}</th></tr></thead>
          <tbody><tr v-for="c in shown" :key="c.item_code" :class="{ on: cur?.item_code === c.item_code }" style="cursor:pointer" @click="pick(c)">
            <td class="mono">{{ c.item_code }}</td><td>{{ c.name }}<div v-if="c.spec" class="muted">{{ c.spec }}</div></td><td>{{ $t(o.kinds[c.kind]) }}</td>
            <td class="mono">{{ c.location || '' }}</td>
            <td class="num" :class="{ bad: c.min_qty != null && c.crib < c.min_qty }">{{ n(c.crib) }}</td><td class="num">{{ n(c.use) }}</td><td class="num">{{ n(c.regrind) }}</td>
            <td class="num">{{ c.min_qty ?? '—' }}</td><td class="num">{{ c.price != null ? money(c.price) : '—' }}</td></tr></tbody>
        </table>
      </section>
      <section v-if="form" class="card side">
        <div class="card-head"><h2>{{ form.item_code && known(form.item_code) ? form.item_code : $t('新建刀具零件') }}</h2></div>
        <div v-if="cur" class="mv">
          <h3>{{ $t('记一笔') }}</h3>
          <div class="field-row">
            <select v-model="mv.kind"><option v-for="(l, k) in o.move_kinds" :key="k" :value="k" :disabled="k === 'adjust' && !o.can_adjust">{{ $t(l) }}</option></select>
            <input v-model.number="mv.qty" type="number" step="any" :placeholder="$t('数量')" style="width:90px">
          </div>
          <div class="field-row">
            <input v-model="mv.work_order" :placeholder="$t('工单（可空）')"><input v-model="mv.machine" :placeholder="$t('机床（可空）')">
          </div>
          <div class="field-row"><input v-model="mv.note" :placeholder="mv.kind === 'adjust' ? $t('盘点调整的原因（必填；少了写负数）') : $t('备注')" class="grow">
            <label v-if="mv.kind === 'scrap'" class="small"><input v-model="mv.from_crib" type="checkbox"> {{ $t('从刀具库报废') }}</label></div>
          <button class="btn primary" type="button" @click="record">{{ $t('记账') }}</button>
          <table v-if="hist.length" class="t small"><tbody><tr v-for="h in hist" :key="h.id">
            <td class="mono">{{ day(h.at) }}</td><td>{{ $t(o.move_kinds[h.kind]) }}</td><td class="num">{{ n(h.qty) }}</td><td>{{ h.by_name }}</td><td class="muted">{{ [h.work_order, h.machine, h.note].filter(Boolean).join(' · ') }}</td></tr></tbody></table>
        </div>
        <h3>{{ $t('刀具零件资料') }}</h3>
        <div class="grid2">
          <label>{{ $t('物料编码') }}<input v-model="form.item_code" :disabled="!!cur"></label>
          <label>{{ $t('种类') }}<select v-model="form.kind"><option v-for="(l, k) in o.kinds" :key="k" :value="k">{{ $t(l) }}</option></select></label>
          <label class="span2">{{ $t('名称') }}<input v-model="form.name"></label>
          <label class="span2">{{ $t('规格') }}<input v-model="form.spec" :placeholder="$t('如 CNMG120408-PM、Ø10 四刃 刃长 22')"></label>
          <label>{{ $t('厂家') }}<input v-model="form.vendor"></label><label>{{ $t('厂家型号') }}<input v-model="form.vendor_code"></label>
          <label>{{ $t('单价') }}<input v-model="form.price" type="number" step="any" min="0"></label><label>{{ $t('单位') }}<input v-model="form.uom"></label>
          <label>{{ $t('最低库存') }}<input v-model="form.min_qty" type="number" step="any" min="0"></label><label>{{ $t('补货量') }}<input v-model="form.reorder_qty" type="number" step="any" min="0"></label>
          <label>{{ $t('最多修磨次数') }}<input v-model="form.regrind_max" type="number" step="1" min="0"></label><label>{{ $t('库位') }}<input v-model="form.location" :placeholder="$t('刀柜-格')"></label>
        </div>
        <p class="small muted">{{ $t('没填的不写：单价、最低库存空着时，库存金额、补货提醒不算这一种') }}</p>
        <button class="btn" type="button" @click="saveComp">{{ $t('保存') }}</button>
      </section>
    </div>

    <!-- ② 流水 -->
    <section v-if="o && tab === 'moves'" class="card">
      <table class="t small"><thead><tr><th>#</th><th>{{ $t('时间') }}</th><th>{{ $t('种类') }}</th><th>{{ $t('物料编码') }}</th><th class="num">{{ $t('数量') }}</th>
        <th>{{ $t('从') }}</th><th>{{ $t('到') }}</th><th>{{ $t('人') }}</th><th>{{ $t('工单 · 机床 · 备注') }}</th><th>{{ $t('ERP 提议') }}</th></tr></thead>
        <tbody><tr v-for="h in moves" :key="h.id"><td class="mono">{{ h.id }}</td><td class="mono">{{ day(h.at) }}</td><td>{{ $t(o.move_kinds[h.kind]) }}</td>
          <td class="mono">{{ h.item_code }}</td><td class="num">{{ n(h.qty) }}</td><td>{{ h.from_place ? $t(o.places[h.from_place]) : '—' }}</td>
          <td>{{ h.to_place ? $t(o.places[h.to_place]) : '—' }}</td><td>{{ h.by_name }}</td><td class="muted">{{ [h.work_order, h.machine, h.note].filter(Boolean).join(' · ') }}</td>
          <td class="mono">{{ h.proposal_id || '' }}</td></tr></tbody></table>
    </section>

    <!-- ③ 刀具组装 -->
    <div v-if="o && tab === 'asm'" class="row">
      <section class="card grow">
        <div v-if="!o.assemblies.length" class="empty">{{ $t('还没有刀具组装：在右边组一把，或从问渠CAM 刀具库导入') }}</div>
        <table v-else class="t small"><thead><tr><th>{{ $t('编号') }}</th><th>{{ $t('名称') }}</th><th>{{ $t('零件') }}</th><th>{{ $t('问渠CAM 刀具') }}</th></tr></thead>
          <tbody><tr v-for="a in o.assemblies" :key="a.id"><td class="mono">{{ a.id }}</td><td>{{ a.name }}</td>
            <td>{{ a.components.map((x) => x.item_code + (x.qty !== 1 ? ' × ' + x.qty : '')).join(' + ') }}</td>
            <td class="small">{{ a.cam_tool ? a.cam_tool.id + (a.cam_tool.holder?.profile_mm ? $t('（含刀柄外形）') : '') : '—' }}</td></tr></tbody></table>
      </section>
      <section class="card side">
        <h3>{{ $t('组一把刀') }}</h3>
        <label>{{ $t('编号') }}<input v-model="asm.id" placeholder="EM10@BT40-ER32"></label>
        <label>{{ $t('名称') }}<input v-model="asm.name"></label>
        <div v-for="(x, i) in asm.components" :key="i" class="field-row">
          <select v-model="x.item_code"><option v-for="c in o.components" :key="c.item_code" :value="c.item_code">{{ c.item_code }} {{ c.name }}</option></select>
          <input v-model.number="x.qty" type="number" min="1" step="1" style="width:64px">
          <button class="linkbtn" type="button" @click="asm.components.splice(i, 1)">✕</button>
        </div>
        <button class="linkbtn" type="button" @click="asm.components.push({ item_code: '', qty: 1 })">{{ $t('加一个零件') }}</button>
        <div><button class="btn" type="button" @click="saveAsm">{{ $t('保存组装') }}</button></div>
      </section>
    </div>

    <!-- ④ 刀具个体（扫码） -->
    <div v-if="o && tab === 'inst'" class="row">
      <section class="card grow">
        <div class="field-row"><input ref="scan" v-model="code" class="grow" :placeholder="$t('扫刀具条码，或输入后回车')" @keyup.enter="find"><button class="btn" type="button" @click="find">{{ $t('查') }}</button></div>
        <div v-if="it" class="card inner">
          <div class="card-head"><h2 class="mono">{{ it.barcode }}</h2><span class="pill">{{ $t(o.instance_states[it.state]) }}</span>
            <span class="small muted">{{ it.assembly }}{{ it.machine ? ' · ' + it.machine + (it.pocket != null ? ' T' + it.pocket : '') : '' }}</span></div>
          <p class="small">{{ $t('已用切削时间 {a} 分钟', { a: n(it.used_min) }) }}<span v-if="it.life_min">{{ $t('，寿命 {a} 分钟', { a: n(it.life_min) }) }}</span>{{ $t('；已修磨 {a} 次', { a: it.regrinds }) }}</p>
          <div class="field-row">
            <input v-model="act.machine" :placeholder="$t('机床')" style="width:110px"><input v-model.number="act.pocket" type="number" :placeholder="$t('刀位')" style="width:70px">
            <input v-model.number="act.used_min" type="number" step="any" :placeholder="$t('这次切削分钟（可空）')" style="width:150px">
          </div>
          <div class="field-row"><button v-for="(l, k) in o.instance_actions" :key="k" class="btn sm" type="button" @click="doAct(k)">{{ $t(l) }}</button></div>
        </div>
        <table class="t small"><thead><tr><th>{{ $t('条码') }}</th><th>{{ $t('组装') }}</th><th>{{ $t('状态') }}</th><th>{{ $t('机床 / 刀位') }}</th><th class="num">{{ $t('已用分钟') }}</th><th class="num">{{ $t('寿命') }}</th><th class="num">{{ $t('修磨') }}</th></tr></thead>
          <tbody><tr v-for="i in o.instances" :key="i.barcode" style="cursor:pointer" @click="code = i.barcode; find()"><td class="mono">{{ i.barcode }}</td><td class="mono">{{ i.assembly }}</td>
            <td>{{ $t(o.instance_states[i.state]) }}</td><td>{{ i.machine || '' }}{{ i.pocket != null ? ' T' + i.pocket : '' }}</td>
            <td class="num" :class="{ bad: i.life_min && i.used_min >= i.life_min }">{{ n(i.used_min) }}</td><td class="num">{{ i.life_min ?? '—' }}</td><td class="num">{{ i.regrinds }}</td></tr></tbody></table>
      </section>
      <section class="card side">
        <h3>{{ $t('登记一把刀（贴条码）') }}</h3>
        <label>{{ $t('条码') }}<input v-model="ni.barcode"></label>
        <label>{{ $t('刀具组装') }}<select v-model="ni.assembly"><option v-for="a in o.assemblies" :key="a.id" :value="a.id">{{ a.id }}</option></select></label>
        <label>{{ $t('寿命（切削分钟，可空）') }}<input v-model="ni.life_min" type="number" step="any" min="0"></label>
        <button class="btn" type="button" @click="addInst">{{ $t('登记') }}</button>
      </section>
    </div>

    <!-- ⑤ 导入导出 -->
    <section v-if="o && tab === 'io'" class="card">
      <h3>{{ $t('从问渠CAM 刀具库导入') }}</h3>
      <p class="small muted">{{ $t('选问渠CAM 的刀具库文件（.json）：每把刀成为刀具零件（整体刀 / 刀片），刀柄、刀杆另成零件，刀加刀柄成为一个刀具组装（带刀柄外形）。已有的零件不覆盖') }}</p>
      <input type="file" accept=".json,application/json" @change="importCam">
      <h3>{{ $t('导出给别的 ERP（CSV）') }}</h3>
      <p class="small muted">{{ $t('金蝶、用友、Odoo 等先用 CSV 交换：刀具零件与库存一份，库存流水一份') }}</p>
      <div class="field-row"><button class="btn" type="button" @click="dl('components.csv', 'tool-components.csv')">{{ $t('刀具零件与库存') }}</button>
        <button class="btn" type="button" @click="dl('moves.csv', 'tool-moves.csv')">{{ $t('库存流水') }}</button></div>
    </section>

    <ProposalModal v-if="pid" :pid="pid" @close="pid = null; load()" @done="load()" />
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue';
import ProposalModal from '../components/ProposalModal.vue';
import { get, post, session } from '../lib/api';
import { t } from '../lib/i18n';

const TABS = { stock: '库存', moves: '流水', asm: '刀具组装', inst: '刀具个体', io: '导入导出' };
const tab = ref('stock');
const o = ref(null);
const err = ref('');
const msg = ref('');
const kind = ref('');
const q = ref('');
const cur = ref(null);
const form = ref(null);
const hist = ref([]);
const moves = ref([]);
const mv = reactive({ kind: 'issue', qty: null, work_order: '', machine: '', note: '', from_crib: false });
const asm = reactive({ id: '', name: '', components: [{ item_code: '', qty: 1 }] });
const ni = reactive({ barcode: '', assembly: '', life_min: '' });
const code = ref('');
const it = ref(null);
const act = reactive({ machine: '', pocket: null, used_min: null });
const pid = ref(null);

const n = (v) => (v == null ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 3 }));
const money = (v) => Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const day = (s) => (s ? String(s).slice(0, 16).replace('T', ' ') : '');
const known = (c) => !!o.value?.components.find((x) => x.item_code === c);
const shown = computed(() => (o.value?.components || []).filter((c) => (!kind.value || c.kind === kind.value)
  && (!q.value || [c.item_code, c.name, c.spec, c.location].join(' ').toLowerCase().includes(q.value.toLowerCase()))));

async function run(fn, ok) {
  err.value = ''; msg.value = '';
  try { const r = await fn(); if (ok) msg.value = typeof ok === 'function' ? ok(r) : ok; return r; } catch (e) { err.value = e.message; return null; }
}
async function load() {
  await run(async () => { o.value = await get('/tooling'); if (tab.value === 'moves') moves.value = await get('/tooling/moves?limit=500'); });
  if (cur.value) cur.value = o.value?.components.find((c) => c.item_code === cur.value.item_code) || null;
}
watch(tab, (t) => { if (t === 'moves') load(); });
function edit(c) { form.value = { ...c }; if (!known(c.item_code)) cur.value = null; }
async function pick(c) { cur.value = c; edit(c); hist.value = await get('/tooling/moves?limit=20&item_code=' + encodeURIComponent(c.item_code)); }
async function saveComp() {
  const body = { ...form.value };
  for (const k of ['price', 'min_qty', 'reorder_qty', 'regrind_max']) if (body[k] === '' || body[k] == null) delete body[k];
  const r = await run(() => post('/tooling/components', body), t('已保存'));
  if (r) { await load(); pick(o.value.components.find((c) => c.item_code === r.item_code)); }
}
async function record() {
  const body = { kind: mv.kind, item_code: cur.value.item_code, qty: mv.qty, work_order: mv.work_order, machine: mv.machine, note: mv.note };
  if (mv.kind === 'scrap' && mv.from_crib) body.from_place = 'crib';
  const r = await run(() => post('/tooling/moves', body), (x) => t('已记账 #{a}', { a: x.id }));
  if (r) { mv.qty = null; mv.note = ''; await load(); pick(cur.value); }
}
async function reorder() { const r = await run(() => post('/tooling/reorder')); if (r) pid.value = r.proposal_id; }
async function saveAsm() {
  const r = await run(() => post('/tooling/assemblies', { ...asm, components: asm.components.filter((x) => x.item_code) }), t('组装已保存'));
  if (r) { Object.assign(asm, { id: '', name: '', components: [{ item_code: '', qty: 1 }] }); load(); }
}
async function find() { it.value = await run(() => get('/tooling/instances/' + encodeURIComponent(code.value.trim()))); }
async function doAct(k) {
  const r = await run(() => post(`/tooling/instances/${encodeURIComponent(it.value.barcode)}/${k}`, { ...act }), t('好了'));
  if (r) { it.value = r; act.used_min = null; load(); }
}
async function addInst() {
  const r = await run(() => post('/tooling/instances', { ...ni, life_min: ni.life_min === '' ? null : ni.life_min }), t('已登记'));
  if (r) { ni.barcode = ''; load(); }
}
async function importCam(e) {
  const f = e.target.files?.[0];
  if (!f) return;
  await run(async () => { const lib = JSON.parse(await f.text()); const r = await post('/tooling/import/cam', lib); await load(); return r; },
    (r) => t('新增刀具零件 {a} 种，刀具组装 {b} 个', { a: r.components_added.length, b: r.assemblies.length }));
  e.target.value = '';
}
async function dl(path, name) {
  await run(async () => {
    const r = await fetch('/api/tooling/export/' + path, { headers: session.token ? { 'x-wq-token': session.token } : {} });
    if (!r.ok) throw new Error(await r.text());
    const a = document.createElement('a');
    a.href = URL.createObjectURL(await r.blob());
    a.download = name;
    a.click();
    URL.revokeObjectURL(a.href);
  });
}
onMounted(load);
</script>

<style scoped>
.row { display: flex; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.grow { flex: 1 1 520px; min-width: 0; }
.side { flex: 0 1 380px; min-width: 300px; }
.tabs { margin-left: auto; display: flex; gap: 4px; flex-wrap: wrap; }
.tabs button { height: 30px; padding: 0 12px; border: 1px solid var(--line); background: var(--surface); border-radius: 6px; cursor: pointer; }
.tabs button.on { background: var(--accent); color: #fff; border-color: var(--accent); }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 12px; }
.k { display: flex; flex-direction: column; gap: 4px; }
.k b { font-size: 22px; }
.bad { color: var(--bad, #b42323); }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 10px; }
.grid2 label, .side > label { display: flex; flex-direction: column; font-size: 12px; gap: 2px; min-width: 0; }
.grid2 input, .grid2 select, .side > label input, .side > label select { width: 100%; box-sizing: border-box; min-width: 0; }
.mv td { white-space: nowrap; }
.mv td:last-child { white-space: normal; }
.span2 { grid-column: span 2; }
.field-row { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin: 6px 0; }
.mv { border-bottom: 1px solid var(--line); padding-bottom: 8px; margin-bottom: 8px; }
.inner { margin: 8px 0; }
tr.on { background: var(--accent-soft, #eef3ff); }
.ok { color: #1f7a3a; margin: 6px 0; }
@media (max-width: 720px) { .grid2 { grid-template-columns: 1fr; } .span2 { grid-column: auto; } }
</style>
