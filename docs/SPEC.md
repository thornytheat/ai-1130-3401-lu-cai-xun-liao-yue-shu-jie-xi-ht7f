# 铝材询料约束解析 · 业务规格

区分牌号与调质，统一长度并保留疑义，目录匹配后给出报价或转技术复核的动作。

挤压厂接单员使用 `result.decision` 处理含牌号和调质的铝型材询价短句。最终交付为可交给报价员的备料约束单。

有效请求的业务拒绝在结果体保留原因与交接动作。格式错误返回 422。输入时间使用样例所列业务日序或相对分钟，窗口结束点采用各阶段声明的比较方式。运行凭证按规范化 UTF-8 JSON 计算摘要，可用 `verify` 核对。

## 决策阶段

### phrase_spans

从原始短句采集牌号、调质及尺寸跨度，跨组保留可追溯下标。

输入字段 `query`。
  
对账字段 `spans.0.raw`、`spans.1.raw`、`spans.2.start`、`has_grade`。

### temper_alias

牌号和调质均须唯一，重复说出同一型号只计算一次。

输入字段 `spans`。
  
对账字段 `alloy_grades`、`tempers`、`designation`。

### length_units

以十进制量化毫米，仅当规范化后恰有一个长度才进入备料查询。

输入字段 `spans`、`min_mm`。
  
对账字段 `requested_mm`、`length_state`、`length_choices`。

### mill_lookup

只接受同牌号同调质同截面的库存，优先使用余料最少的料号。

输入字段 `mill_stock`、`shape`、`alloy_grades`、`tempers`、`designation`、`requested_mm`。
  
对账字段 `matches.0.sku`、`matches.0.trim_mm`、`screened.0.reason`。

### quote_intake

根据询单完整度和库存交付报价、外采或澄清指令，并保留余量和用途。

输入字段 `matches`、`designation`、`requested_mm`、`length_state`、`shape`。
  
对账字段 `decision`、`handoff.sku`、`trim_mm`、`handoff.desk`。

## 整单备料（cut_plan）

询料入口之外，`plan-cuts` 命令与 `/api/cut_plan/plan` 接口按整单多段需求给出车间备料清单，不参与上述五阶段流水线。

输入字段 `order`、`grade`、`temper`、`shape`、`kerf_mm`、`segments`、`mill_stock`，修单时另附 `prior_plan`（旧预留）与 `cut_log`（车间下锯记录）。长度与锯缝接受整数、小数或字符串，一律按十进制精确计算；输出中的毫米数以十进制字符串给出。

- 多段可在同根库存料上套裁，每段均计一次锯缝；段长加锯缝超出可用长度的组合一律不得放行，不因舍入误差通融。
- 下锯记录按账面库存对账：已切下的料（含锯缝）永久扣减，即使对应段已被改掉也不退回原料库存；记录超出账面料长视为对账失败。
- 已切且仍合用的段直接记为已切；被改短到不够用的切料记为废料并重新备料。
- 库存更新后重排，优先保证整单备齐，其次尽量沿用旧预留，再次使占用料账面总长最小；旧预留不得让本来备得齐的单子缺料。

对账字段 `status`、`prep_list`、`already_cut`、`shortages`、`kept_reservations`、`released_reservations`、`waste`、`screened`。
