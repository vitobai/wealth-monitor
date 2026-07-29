const S = {user:null, users:[], window:"1m", range:"", sort:"market_value_cny", desc:true, data:null, status:null};
const charts = new Map();
let chartSequence = 0;
const q = selector => document.querySelector(selector);
const qa = selector => [...document.querySelectorAll(selector)];
const esc = value => String(value ?? "—").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const money = value => value === null || value === undefined ? "／" : new Intl.NumberFormat("zh-CN",{style:"currency",currency:"CNY",maximumFractionDigits:2}).format(Number(value));
const number = value => new Intl.NumberFormat("zh-CN",{maximumFractionDigits:4}).format(Number(value));
const pct = value => value === null || value === undefined ? "／" : `${(Number(value)*100).toFixed(2)}%`;
const dateTime = value => value ? new Date(value).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}) : "—";
const dateOnly = value => value ? String(value).slice(0,10) : "—";
const currentUser = () => S.users.find(user => user.id === S.user);

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "请求失败");
  return data;
}

function toast(message, error=false) {
  const el = q("#toast");
  el.textContent = message;
  el.className = `show${error ? " error" : ""}`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.className = "", 4200);
}

function params() {
  if (!S.user) throw new Error("请先选择用户");
  const result = new URLSearchParams({user_id:S.user,window:S.window});
  if (q("#asof").value) result.set("as_of", q("#asof").value);
  if (S.range) {
    const [start,end] = S.range.split("|");
    result.set("snapshot_start",start);
    result.set("snapshot_end",end);
  }
  return result;
}

function statusBadge(status) {
  const labels = {
    success:"成功", fresh:"今日已获取", failed:"失败", running:"获取中",
    never:"未获取", not_supported:"无公开接口", completed:"完成",
    completed_with_errors:"部分失败", importing:"处理中"
  };
  return `<span class="status ${esc(status || "never")}">${labels[status] || labels.never}</span>`;
}

function lifetimeCell(product) {
  const result = product.returns.lifetime_xirr;
  if (!result.available) return `<span class="dash" title="${esc(result.reason)}">／</span>`;
  const title = `${result.method} · ${result.actual_start} → ${result.actual_end} · ${result.annualization_quality?.label || ""}`;
  return `<span class="rate primary-rate" title="${esc(title)}">${pct(result.annualized_rate)}</span><br><span class="sub">累计 ${money(result.cumulative_profit_cny)} · ${pct(result.cumulative_rate)}</span>`;
}

function actualCell(product) {
  const result = product.my_snapshot_return;
  if (!result?.available) return `<span class="dash" title="${esc(result?.reason || "当前所选快照不可比")}">／</span>`;
  const title = `${result.actual_start} → ${result.actual_end} · ${result.method} · ${result.annualization_quality?.label || ""}`;
  return `<span class="rate primary-rate" title="${esc(title)}">${pct(result.annualized_rate)}</span><br><span class="sub">区间 ${pct(result.rate)} · ${result.coverage_days}天</span>`;
}

function marketCell(product) {
  const result = product.returns.product_interval;
  if (!result?.available) return `<span class="dash" title="${esc(result?.reason || "缺少公开净值")}">／</span>`;
  const title = `${result.actual_start} → ${result.actual_end} · ${result.method}`;
  return `<span class="rate primary-rate" title="${esc(title)}">${pct(result.rate)}</span>`;
}

function recommendationBadge(recommendation) {
  if (!recommendation) return "";
  const title = `${recommendation.reason || ""}${recommendation.action ? ` 建议动作：${recommendation.action}` : ""}`;
  return `<span class="signal ${esc(recommendation.level)}" title="${esc(title)}"><i></i>${esc(recommendation.label)}</span>`;
}

function lastTrade(product) {
  if (!product.last_event_date) return `<span class="dash">—</span>`;
  return `${product.last_event_date}<br><span class="sub">${esc(product.last_event_type)} ${money(product.last_event_cash_cny)}</span>`;
}

function productSort(items) {
  const key = S.sort;
  const getter = product => ({
    lifetime: product.returns.lifetime_xirr.annualized_rate,
    mine: product.my_snapshot_return?.annualized_rate,
    product: product.returns.product_interval.rate,
    recommendation: product.recommendation?.priority,
    market_value_cny: Number(product.market_value_cny)
  })[key] ?? product[key];
  return [...items].sort((left,right) => {
    const a = getter(left) ?? (typeof getter(right) === "string" ? "" : -Infinity);
    const b = getter(right) ?? (typeof a === "string" ? "" : -Infinity);
    return (a > b ? 1 : a < b ? -1 : 0) * (S.desc ? -1 : 1);
  });
}

function renderAllocation(target, rows, total, showAnnualized=false) {
  q(target).innerHTML = rows.map(row => {
    const share = total ? row.market_value_cny / total : 0;
    const complete = row.return_coverage_ratio >= .999;
    const annualized = complete ? pct(row.annualized_rate) : "／";
    const annualizedTitle = complete
      ? "按该类别全部产品的完整持有期现金流计算"
      : "部分产品缺少完整现金流，暂不展示类别年化";
    return `<div class="allocation-row">
      <div class="allocation-meta"><span>${esc(row.name)} <span class="sub">${row.product_count}项</span></span><b>${pct(share)}</b></div>
      <div class="allocation-detail"><span>${money(row.market_value_cny)}</span>${showAnnualized ? `<span title="${annualizedTitle}">完整持有期年化 <b>${annualized}</b></span>` : ""}</div>
      <progress class="bar" max="1" value="${Math.max(0, Math.min(1, share))}" aria-label="${esc(row.name)}占比 ${pct(share)}"></progress>
    </div>`;
  }).join("");
}

function renderProducts(data) {
  const statusFilter = q("#filter").value;
  const platform = q("#platform-filter").value;
  const currentOnly = q("#current-only").checked;
  const products = productSort(data.products).filter(product => {
    if (currentOnly && (product.visibility !== "active" || Number(product.market_value_cny || 0) <= 0)) return false;
    if (platform && product.platform !== platform) return false;
    if (statusFilter === "closed") return product.visibility === "closed";
    if (statusFilter) return product.recommendation?.level === statusFilter;
    return true;
  });
  q("#products").innerHTML = products.map(product => `<tr class="clickable" data-id="${esc(product.id)}">
    <td class="product-name"><strong>${esc(product.name)}${product.source_code ? `<span class="code">${esc(product.source_code)}</span>` : ""}</strong>
      <span class="sub">${esc(product.platform)} · ${esc(product.asset_class)}${product.visibility === "closed" ? " · 已清仓" : ""}</span></td>
    <td class="right" title="持仓截至 ${dateOnly(product.as_of_date)}"><strong>${money(product.market_value_cny)}</strong></td>
    <td>${lifetimeCell(product)}</td>
    <td>${actualCell(product)}</td>
    <td>${marketCell(product)}</td>
    <td class="signal-cell">${recommendationBadge(product.recommendation)}</td>
    <td>${lastTrade(product)}</td>
  </tr>`).join("");
  qa("#products tr").forEach(row => row.addEventListener("click", () => showDetail(row.dataset.id)));
}

function render(data) {
  S.data = data;
  q("#coverage").textContent = `截至 ${data.report_as_of || "—"} · 持仓覆盖 ${data.coverage_start || "—"} 至 ${data.coverage_end || "—"} · ${data.product_count} 个产品`;
  q("#asof").value = data.report_as_of || "";
  const ranges = data.snapshot_ranges || [];
  q("#snapshot-range").innerHTML = ranges.length
    ? ranges.map(range => `<option value="${range.start}|${range.end}">${range.label}</option>`).join("")
    : `<option value="">暂无可比快照区间</option>`;
  if (data.selected_snapshot_range) S.range = `${data.selected_snapshot_range.start}|${data.selected_snapshot_range.end}`;
  q("#snapshot-range").value = S.range;
  const lifetime = data.lifetime_summary;
  const snapshot = data.snapshot_summary;
  q("#lifetime-note").textContent = lifetime.available ? `收益覆盖当前市值的 ${(lifetime.coverage_ratio*100).toFixed(0)}%` : "累计收益待补充历史流水";
  const metricRows = [
    ["组合年化",lifetime.available ? pct(lifetime.annualized_rate) : "／","资金加权 XIRR","positive"],
    ["实际区间收益",snapshot.available ? pct(snapshot.rate) : "／",snapshot.available ? `${snapshot.product_count} 个产品 · ${money(snapshot.profit_cny)}` : "无可比快照",snapshot.rate >= 0 ? "positive" : "negative"],
    ["当前市值",money(data.current_value_cny),"全部可见持仓",""],
    ["累计收益",lifetime.available ? money(lifetime.cumulative_profit_cny) : "／",lifetime.available ? `覆盖 ${lifetime.product_count} 个产品` : "缺少完整流水","positive"],
    ["累计收益率",lifetime.available ? pct(lifetime.cumulative_rate) : "／","完整持有期","positive"]
  ];
  q("#metrics").innerHTML = metricRows.map(row => `<div class="metric"><span class="muted">${row[0]}</span><b class="${row[3]}">${row[1]}</b><span class="sub">${row[2]}</span></div>`).join("");
  renderAllocation("#asset-allocation", data.by_asset_class, data.current_value_cny, true);
  renderAllocation("#platform-allocation", data.by_platform, data.current_value_cny);
  const review = data.portfolio_review;
  const topActions = (review.top_actions || []).map(item => `<button class="review-action" data-product-id="${esc(item.product_id)}">
    <strong>${esc(item.name)}</strong><span>${esc(item.action)}</span>
  </button>`).join("");
  q("#portfolio-review").innerHTML = `<div class="portfolio-review ${esc(review.level)}">
    ${recommendationBadge({level:review.level,label:review.title,reason:review.detail})}
    <p>${esc(review.detail)}</p>
    ${topActions ? `<div class="review-actions">${topActions}</div>` : ""}
    <div class="review-counts"><span>优先复盘 ${review.counts.review}</span><span>观察 ${review.counts.watch}</span><span>良好 ${review.counts.keep}</span><span>待补 ${review.counts.missing}</span></div>
  </div>`;
  qa(".review-action").forEach(button => button.addEventListener("click",() => showDetail(button.dataset.productId)));
  const activeFunds = data.products.filter(product => product.visibility === "active" && product.product_kind === "fund" && product.source_code);
  const latestSuccess = activeFunds.map(product => product.public_data.last_success_at).filter(Boolean).sort().at(-1);
  const failures = activeFunds.filter(product => product.public_data.status === "failed").length;
  q("#refresh-meta").textContent = latestSuccess
    ? `最近成功 ${dateTime(latestSuccess)} · ${activeFunds.length}只${failures ? ` · ${failures}项失败` : ""}`
    : "公开数据尚未获取";
  q("#refresh").title = "页面打开只读取本地缓存；服务运行时会在交易日 20:00 后每天至多自动尝试一次，也可手动刷新。";
  q("#market-column-label").textContent = `产品${data.window_label || ""}`;
  const platforms = [...new Set(data.products.map(product => product.platform))].sort();
  const selected = q("#platform-filter").value;
  q("#platform-filter").innerHTML = `<option value="">全部平台</option>${platforms.map(item => `<option value="${esc(item)}">${esc(item)}</option>`).join("")}`;
  q("#platform-filter").value = selected;
  renderProducts(data);
}

async function load() {
  try {
    render(await api(`/api/dashboard?${params()}`));
  } catch (error) {
    q("#coverage").textContent = error.message;
    toast(error.message,true);
  }
}

function chart(points, options) {
  const data = points
    .map(item => ({...item, _time:new Date(item[options.dateKey]).getTime(), _value:Number(item[options.valueKey])}))
    .filter(item => Number.isFinite(item._time) && Number.isFinite(item._value))
    .sort((a,b) => a._time-b._time);
  if (data.length < 2) return `<div class="empty">至少需要两个数据点才能展示。</div>`;
  const id = `chart-${++chartSequence}`;
  const width = 760, height = 260, margin = {left:70,right:18,top:18,bottom:42};
  const plotWidth = width-margin.left-margin.right, plotHeight = height-margin.top-margin.bottom;
  const minTime = data[0]._time, maxTime = data.at(-1)._time;
  const values = data.map(item => item._value);
  let minValue = Math.min(...values), maxValue = Math.max(...values);
  const padding = (maxValue-minValue || Math.max(Math.abs(maxValue)*.05,1))*.12;
  minValue -= padding; maxValue += padding;
  const x = time => margin.left + (time-minTime)/(maxTime-minTime || 1)*plotWidth;
  const y = value => margin.top + (maxValue-value)/(maxValue-minValue || 1)*plotHeight;
  data.forEach(item => { item._x=x(item._time); item._y=y(item._value); });
  const yTicks = Array.from({length:5},(_,index) => minValue+(maxValue-minValue)*index/4);
  const xTicks = Array.from({length:4},(_,index) => minTime+(maxTime-minTime)*index/3);
  const path = data.length >= 3 ? `<path d="${data.map((item,index) => `${index ? "L" : "M"} ${item._x.toFixed(2)} ${item._y.toFixed(2)}`).join(" ")}" fill="none" stroke="${options.color}" stroke-width="2.5"/>` : "";
  const dots = data.map(item => `<circle cx="${item._x}" cy="${item._y}" r="${data.length < 3 ? 4.5 : 2}" fill="${options.color}"><title>${item[options.dateKey]} ${options.format(item._value)}</title></circle>`).join("");
  const allEvents = options.events || [];
  const visibleEvents = allEvents.filter(event => {
    const time = new Date(event.event_date).getTime();
    return time >= minTime && time <= maxTime;
  });
  const eventKind = event => /分红|dividend/.test(event.event_type)
    ? "income" : /买|申购|认购|转入|转换|buy|purchase|deposit/.test(event.event_type)
      ? "buy" : /卖|赎回|强赎|转出|sell|redeem|withdraw/.test(event.event_type) ? "sell" : "other";
  const eventAmount = event => `${eventKind(event) === "income" ? "+" : ""}${money(event.cash_cny)}`;
  const events = visibleEvents.map(event => {
    const eventX = x(new Date(event.event_date).getTime());
    const type = eventKind(event);
    const label = `${event.event_date} ${event.event_type} ${eventAmount(event)}`;
    return `<g class="event-node event-${type}" tabindex="0" role="img" aria-label="${esc(label)}" data-label="${esc(label)}">
      <path d="M ${eventX-6} ${height-margin.bottom+16} L ${eventX+6} ${height-margin.bottom+16} L ${eventX} ${height-margin.bottom+4} Z"></path>
      <title>${esc(label)}</title></g>`;
  }).join("");
  const eventChips = visibleEvents.map(event => {
    const type = eventKind(event);
    return `<span class="event-chip ${type}"><i></i>${esc(event.event_date.slice(5))} ${esc(event.event_type)} ${eventAmount(event)}</span>`;
  }).join("");
  const cashSummary = [
    ["income","现金分红",allEvents.filter(event => eventKind(event) === "income"),"已计入完整收益"],
    ["sell","卖出／赎回取回",allEvents.filter(event => eventKind(event) === "sell"),"不是利润，已计入现金流"],
  ].filter(([, ,items]) => items.length).map(([type,label,items,note]) => {
    const total = items.reduce((sum,event) => sum+Number(event.cash_cny || 0),0);
    const latest = items.map(event => event.event_date).sort().at(-1);
    return `<div class="cash-flow-pill ${type}"><i></i><span><strong>${label} ${money(total)}</strong><small>${items.length}笔 · 最近 ${latest} · ${note}</small></span></div>`;
  }).join("");
  const hiddenEventCount = allEvents.length - visibleEvents.length;
  charts.set(id,{data,options,margin,plotWidth});
  const rows = data.map(item => `<tr><td>${esc(item[options.dateKey])}</td><td>${options.format(item._value)}</td><td>${esc(item.source || "本地账本")}</td></tr>`).join("");
  return `<div class="chart-shell" data-chart="${id}">
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(options.label)}">
      ${yTicks.map(value => `<line class="chart-gridline" x1="${margin.left}" x2="${width-margin.right}" y1="${y(value)}" y2="${y(value)}"/><text class="chart-axis" x="${margin.left-8}" y="${y(value)+3}" text-anchor="end">${esc(options.axis(value))}</text>`).join("")}
      ${xTicks.map(value => `<text class="chart-axis" x="${x(value)}" y="${height-14}" text-anchor="middle">${new Date(value).toISOString().slice(0,10)}</text>`).join("")}
      <text class="chart-axis" x="12" y="13">${esc(options.unit)}</text>
      ${path}${dots}${events}
      <line class="chart-cross" x1="0" x2="0" y1="${margin.top}" y2="${height-margin.bottom}" stroke="#7b8493" stroke-dasharray="3 3" visibility="hidden"/>
      <circle class="chart-focus" r="5" fill="#fff" stroke="${options.color}" stroke-width="2" visibility="hidden"/>
      <rect class="chart-hit" data-id="${id}" x="${margin.left}" y="${margin.top}" width="${plotWidth}" height="${plotHeight}" fill="transparent"/>
    </svg>
    <div class="chart-tooltip"></div>
    ${data.length === 2 ? `<div class="chart-note">仅有两个数据点，以离散点展示，不连接成趋势线。</div>` : ""}
    ${cashSummary ? `<div class="cash-flow-summary">${cashSummary}</div>` : ""}
    ${eventChips ? `<div class="chart-events">${eventChips}</div>` : ""}
    ${hiddenEventCount > 0 ? `<div class="chart-note">${hiddenEventCount} 条交易在当前图表时间范围外，详见下方交易记录。</div>` : ""}
    <details class="chart-data"><summary>查看图表数据</summary><table><thead><tr><th>日期</th><th>数值</th><th>来源</th></tr></thead><tbody>${rows}</tbody></table></details>
  </div>`;
}

function bindCharts() {
  qa(".chart-hit").forEach(hit => {
    const config = charts.get(hit.dataset.id);
    const shell = hit.closest(".chart-shell");
    const tooltip = shell.querySelector(".chart-tooltip");
    const cross = shell.querySelector(".chart-cross");
    const focus = shell.querySelector(".chart-focus");
    hit.addEventListener("pointermove", event => {
      const bounds = hit.getBoundingClientRect();
      const ratio = Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width));
      const targetX = config.margin.left + ratio*config.plotWidth;
      const item = config.data.reduce((best,current) => Math.abs(current._x-targetX) < Math.abs(best._x-targetX) ? current : best);
      cross.setAttribute("x1",item._x); cross.setAttribute("x2",item._x); cross.setAttribute("visibility","visible");
      focus.setAttribute("cx",item._x); focus.setAttribute("cy",item._y); focus.setAttribute("visibility","visible");
      const previous = config.data[config.data.indexOf(item)-1];
      const change = previous ? item._value-previous._value : null;
      tooltip.innerHTML = `<strong>${esc(item[config.options.dateKey])}</strong><br>${esc(config.options.label)}：${config.options.format(item._value)}
        ${change === null ? "" : `<br>较上一点：${change >= 0 ? "+" : ""}${config.options.delta(change)}`}
        <br><span class="sub">来源：${esc(item.source || "本地账本")}</span>`;
      tooltip.style.display = "block";
      tooltip.style.left = `${Math.min(shell.clientWidth-220,Math.max(8,event.clientX-shell.getBoundingClientRect().left+12))}px`;
      tooltip.style.top = `${Math.max(8,event.clientY-shell.getBoundingClientRect().top-65)}px`;
    });
    hit.addEventListener("pointerleave", () => {
      tooltip.style.display = "none";
      cross.setAttribute("visibility","hidden");
      focus.setAttribute("visibility","hidden");
    });
  });
  qa(".event-node").forEach(node => {
    const shell = node.closest(".chart-shell");
    const tooltip = shell.querySelector(".chart-tooltip");
    const show = event => {
      const nodeBounds = node.getBoundingClientRect();
      const shellBounds = shell.getBoundingClientRect();
      tooltip.textContent = node.dataset.label;
      tooltip.style.display = "block";
      tooltip.style.left = `${Math.min(shell.clientWidth-220,Math.max(8,nodeBounds.left-shellBounds.left-70))}px`;
      tooltip.style.top = `${Math.max(8,nodeBounds.top-shellBounds.top-42)}px`;
    };
    node.addEventListener("pointerenter", show);
    node.addEventListener("focus", show);
    node.addEventListener("pointerleave", () => { tooltip.style.display = "none"; });
    node.addEventListener("blur", () => { tooltip.style.display = "none"; });
  });
}

function detailMetric(label,value,note) {
  return `<div class="detail-metric"><span class="muted">${label}</span><b>${value}</b><span class="sub">${note}</span></div>`;
}

async function showDetail(id) {
  try {
    charts.clear();
    const [timeline,returns] = await Promise.all([
      api(`/api/products/${encodeURIComponent(id)}/timeline?user_id=${encodeURIComponent(S.user)}`),
      api(`/api/products/${encodeURIComponent(id)}/returns?${params()}`)
    ]);
    const product = timeline.product;
    const lifetime = returns.lifetime_xirr;
    const mine = returns.my_snapshot_return;
    const market = returns.product_interval;
    const risk = returns.risk;
    const dashboardProduct = S.data.products.find(item => item.id === id);
    const recommendation = dashboardProduct?.recommendation;
    const holdingChart = chart(timeline.snapshots,{
      dateKey:"as_of_date",valueKey:"market_value_cny",color:"#2457d6",label:"持仓市值",unit:"人民币",
      format:money,axis:value => value >= 10000 ? `${(value/10000).toFixed(1)}万` : Math.round(value),
      delta:money,events:timeline.events
    });
    const navChart = chart(timeline.nav_quotes,{
      dateKey:"nav_date",valueKey:"nav",color:"#087f5b",label:timeline.quote_kind === "cumulative" ? "累计净值" : "单位净值",unit:"净值",
      format:number,axis:value => Number(value).toFixed(3),delta:value => Number(value).toFixed(4)
    });
    const code = product.source_code ? `<span class="code">${esc(product.source_code)}</span>` : "";
    q("#detail").innerHTML = `<div>
      <p class="eyebrow">产品详情</p><h2>${esc(product.name)} ${code}</h2>
      <div class="detail-meta"><span>${esc(product.platform)}</span><span>·</span><span>${esc(product.asset_class)}</span></div>
    </div>
    <div class="detail-metrics">
      ${detailMetric("完整持有期年化",lifetime.available ? pct(lifetime.annualized_rate) : "／",lifetime.available ? `累计 ${money(lifetime.cumulative_profit_cny)} · ${pct(lifetime.cumulative_rate)} · ${lifetime.annualization_quality?.label || ""}` : lifetime.reason)}
      ${detailMetric("实际区间年化",mine?.available ? pct(mine.annualized_rate) : "／",mine?.available ? `区间 ${pct(mine.rate)} · ${mine.actual_start} → ${mine.actual_end} · ${mine.annualization_quality?.label || ""}` : mine?.reason || "无可比快照")}
      ${detailMetric(`产品${S.data.window_label || ""}收益`,market.available ? pct(market.rate) : "／",market.available ? `${market.actual_start} → ${market.actual_end}` : market.reason)}
      ${detailMetric("当前市值",money(dashboardProduct?.market_value_cny),`建议：${recommendation?.label || "—"}`)}
    </div>
    <div class="chart-grid">
      <div class="chart-card"><div class="section-heading"><h3>我的持仓趋势</h3><span class="muted">实点为持仓快照，现金流单独展示</span></div>${holdingChart}</div>
      <div class="chart-card"><div class="section-heading"><h3>产品净值趋势</h3><span class="muted">${timeline.quote_kind === "cumulative" ? "累计净值，包含分红影响" : "单位净值"}</span></div>${navChart}</div>
    </div>
    <div class="chart-grid">
      <section class="inner-section"><h3>规则单品复盘</h3>
        <p>${recommendationBadge(recommendation)}</p>
        <p class="sub">${esc(recommendation?.reason || "当前数据不足。")}</p>
        ${recommendation?.action ? `<p class="advice-action"><strong>建议动作</strong>${esc(recommendation.action)}</p>` : ""}
      </section>
      <section class="inner-section"><h3>风险观察</h3>
        ${risk.available ? `<p class="sub">所选区间最大回撤 <strong>${pct(risk.max_drawdown)}</strong><br>年化波动率 <strong>${pct(risk.annualized_volatility)}</strong><br>${risk.observations} 个净值样本</p>` : `<p class="sub">${esc(risk.reason)}</p>`}
      </section>
    </div>
    <section class="inner-section"><div class="section-heading"><h3>交易记录</h3><span class="muted">${timeline.events.length} 条</span></div>
      ${timeline.events.length ? `<div class="table-wrap"><table><thead><tr><th>日期</th><th>类型</th><th>金额</th><th>份额</th><th>费用</th></tr></thead><tbody>
        ${timeline.events.map(event => `<tr><td>${event.event_date}</td><td>${esc(event.event_type)}</td><td>${money(event.cash_cny)}</td><td>${number(event.shares || 0)}</td><td>${money(event.fee_cny)}</td></tr>`).join("")}
      </tbody></table></div>` : `<div class="empty">暂无交易记录。</div>`}
    </section>
    <section class="inner-section"><div class="section-heading"><h3>备注</h3><span class="muted">记录复盘和买卖原因</span></div>
      <div class="remark-box"><input id="remark-input" maxlength="1000" placeholder="输入一条备注…"><button id="remark-save">保存</button></div>
      <div class="remarks">${timeline.remarks.length ? timeline.remarks.map(item => `<div class="remark">${esc(item.body)}<br><span class="sub">${dateTime(item.created_at)}</span></div>`).join("") : `<div class="empty">暂无备注。</div>`}</div>
    </section>`;
    q("#detail-dialog").showModal();
    bindCharts();
    q("#remark-save").addEventListener("click",async () => {
      const body = q("#remark-input").value.trim();
      if (!body) return;
      await api(`/api/products/${encodeURIComponent(id)}/remarks`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({user_id:S.user,body})});
      toast("备注已保存");
      q("#detail-dialog").close();
      showDetail(id);
    });
  } catch (error) {
    toast(error.message,true);
  }
}

function renderDataStatus(status) {
  S.status = status;
  const counts = status.funds.reduce((result,fund) => {
    const key = fund.status || "never";
    result[key] = (result[key] || 0)+1;
    return result;
  },{});
  q("#data-summary").innerHTML = [
    `数据库完整性：${status.integrity === "ok" ? "正常" : esc(status.integrity)}`,
    `结构版本：${status.schema_version}`,
    `自动净值：${status.refresh_policy?.enabled ? "20:00 后每日检查" : "已关闭"}`,
    `公开基金：${status.funds.length}`,
    `成功/新鲜：${(counts.success||0)+(counts.fresh||0)}`,
    `失败：${counts.failed||0}`
  ].map(item => `<span class="summary-pill">${item}</span>`).join("");
  q("#fund-status-count").textContent = `${status.funds.length} 个可查询基金`;
  q("#fund-status-list").innerHTML = status.funds.map(fund => `<tr>
    <td><strong>${esc(fund.name)}</strong><span class="code">${esc(fund.source_code)}</span>${fund.last_error ? `<div class="refresh-error">${esc(fund.last_error)}</div>` : ""}</td>
    <td>${statusBadge(fund.status || "never")}</td><td>${dateTime(fund.last_attempt_at)}</td><td>${dateTime(fund.last_success_at)}</td><td>${dateOnly(fund.last_quote_date)}</td>
  </tr>`).join("");
  q("#import-list").innerHTML = status.imports.length ? status.imports.map(item => `<tr>
    <td>${dateTime(item.imported_at)}</td><td>${esc(item.source_name)}</td><td>${esc(item.kind)}</td><td>${statusBadge(item.status)}</td>
    <td>${item.parser_version ? (item.records_parsed || 0) : "历史导入"}${item.error_text ? `<div class="refresh-error">${esc(item.error_text)}</div>` : ""}</td>
  </tr>`).join("") : `<tr><td colspan="5" class="empty">暂无导入记录。</td></tr>`;
}

async function loadDataStatus(open=false) {
  try {
    const status = await api(`/api/data-status?user_id=${encodeURIComponent(S.user)}`);
    renderDataStatus(status);
    if (open && !q("#data-dialog").open) q("#data-dialog").showModal();
  } catch (error) {
    toast(error.message,true);
  }
}

async function refreshPublicData() {
  const button = q("#refresh");
  button.disabled = true;
  button.textContent = "正在逐项获取…";
  try {
    const result = await api("/api/refresh",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({user_id:S.user})});
    const message = `公开数据获取完成：成功 ${result.success_count}，今日已获取 ${result.skipped_count}，失败 ${result.failure_count}`;
    toast(message,result.failure_count > 0);
    await Promise.all([load(),loadDataStatus(false)]);
    if (result.failure_count > 0) q("#data-dialog").showModal();
  } catch (error) {
    toast(error.message,true);
  } finally {
    button.disabled = false;
    button.textContent = "获取最新公开数据";
  }
}

function renderEntryDraft(parsed) {
  const detected = parsed.product || {};
  const products = [...(S.data?.products || [])];
  if (detected.id && !products.some(product => product.id === detected.id)) products.push(detected);
  const productOptions = products
    .sort((left,right) => Number(right.market_value_cny || 0) - Number(left.market_value_cny || 0) || left.name.localeCompare(right.name,"zh-CN"))
    .map(product => {
      const holding = Number(product.market_value_cny || 0) > 0
        ? ` · 当前 ${money(product.market_value_cny)}`
        : " · 已清仓";
      return `<option value="${esc(product.id)}"${product.id === detected.id ? " selected" : ""}>${esc(product.name)}${product.source_code ? `（${esc(product.source_code)}）` : ""}${holding}</option>`;
    })
    .join("");
  const platforms = [...new Set(
    ["支付宝","招商银行","中信银行","手工补录",detected.platform,...products.map(product => product.platform)]
      .filter(Boolean)
  )];
  const kinds = {
    buy:"买入／转入",sell:"卖出／赎回",dividend:"现金分红",
    fee:"单独费用",snapshot:"持仓快照",remark:"备注"
  };
  const user = currentUser();
  q("#chat-result").innerHTML = `<div class="entry-draft">
    <div class="dialog-title">
      <p class="eyebrow">补充事实 · ${esc(user?.display_name || S.user)}</p>
      <h2>核对后写入账本</h2>
      <p class="muted">已有产品的归属信息以账本为准；当前持仓已上传时，无需再填交易后市值。</p>
    </div>
    <section class="entry-step">
      <div class="entry-step-title"><span>1</span><strong>确认产品</strong></div>
      <label class="entry-product-picker">账本产品<select id="entry-product">${productOptions}<option value="__new__"${detected.id ? "" : " selected"}>＋ 新增一个产品</option></select></label>
      <div id="entry-product-context" class="entry-product-context"></div>
      <details id="entry-product-details" class="entry-advanced">
        <summary>新增产品信息</summary>
        <div class="entry-grid compact">
          <label>产品名称<input id="entry-product-name" maxlength="100" value="${esc(detected.name || "")}"></label>
          <label>平台<select id="entry-platform">${platforms.map(platform => `<option${platform === detected.platform ? " selected" : ""}>${esc(platform)}</option>`).join("")}</select></label>
          <label>产品代码<input id="entry-code" maxlength="20" value="${esc(detected.source_code || "")}" placeholder="可选"></label>
          <label>资产类别<select id="entry-asset">${["固收","组合","权益","混合","另类","待分类"].map(item => `<option${item === detected.asset_class ? " selected" : ""}>${item}</option>`).join("")}</select></label>
        </div>
      </details>
    </section>
    <section class="entry-step">
      <div class="entry-step-title"><span>2</span><strong>确认新增事实</strong></div>
      <div class="entry-grid primary">
        <label>记录类型<select id="entry-kind">${Object.entries(kinds).map(([value,label]) => `<option value="${value}"${value === parsed.kind ? " selected" : ""}>${label}</option>`).join("")}</select></label>
        <label>发生日期<input id="entry-date" type="date" value="${esc(parsed.event_date)}"></label>
        <label id="entry-amount-field"><span id="entry-amount-label">金额（元）</span><input id="entry-amount" type="number" min="0" step="0.01" value="${parsed.amount_cny ?? ""}"></label>
        <label class="entry-note">备注<textarea id="entry-note" maxlength="1000" placeholder="可记录买卖原因、期限或其他判断依据"></textarea></label>
      </div>
      <details id="entry-transaction-details" class="entry-advanced">
        <summary>可选交易细节</summary>
        <p class="muted">仅在信息确实可得时填写；留空不会覆盖账本中的当前持仓。</p>
        <div class="entry-grid compact">
          <label id="entry-shares-field">份额<input id="entry-shares" type="number" min="0" step="0.0001" value="${parsed.shares ?? ""}" placeholder="可选"></label>
          <label id="entry-fee-field">手续费（元）<input id="entry-fee" type="number" min="0" step="0.01" value="${parsed.fee_cny || ""}" placeholder="可选"></label>
          <label id="entry-market-value-field">交易后市值（元）<input id="entry-market-value" type="number" min="0" step="0.01" value="${parsed.post_market_value_cny ?? ""}" placeholder="已上传持仓时留空"></label>
        </div>
      </details>
    </section>
    <div class="entry-actions"><button id="confirm-entry">确认写入当前用户账本</button><button id="cancel-entry" class="secondary">取消</button></div>
  </div>`;
  const syncProduct = () => {
    const product = products.find(item => item.id === q("#entry-product").value);
    const existing = Boolean(product);
    ["#entry-product-name","#entry-platform","#entry-code","#entry-asset"].forEach(selector => {
      q(selector).disabled = existing;
    });
    q("#entry-product-details").open = !existing;
    if (!existing) {
      q("#entry-product-context").innerHTML = `<strong>将新建产品</strong><span>请核对平台、代码和资产类别，后续导入会尝试按这些信息匹配。</span>`;
      return;
    }
    q("#entry-product-name").value = product.name;
    q("#entry-platform").value = product.platform;
    q("#entry-code").value = product.source_code || "";
    q("#entry-asset").value = product.asset_class;
    const holding = Number(product.market_value_cny || 0) > 0
      ? `当前持有 ${money(product.market_value_cny)}`
      : "当前市值为 0";
    q("#entry-product-context").innerHTML = `<strong>${esc(product.platform)} · ${esc(product.asset_class)}${product.source_code ? ` · ${esc(product.source_code)}` : ""}</strong>
      <span>${holding}${product.as_of_date ? ` · 截至 ${dateOnly(product.as_of_date)}` : ""}。平台和归属由账本锁定。</span>`;
  };
  const syncKind = () => {
    const kind = q("#entry-kind").value;
    const labels = {buy:"买入金额（元）",sell:"卖出到账（元）",dividend:"现金分红（元）",fee:"费用金额（元）",snapshot:"当前市值（元）"};
    q("#entry-amount-field").hidden = kind === "remark";
    q("#entry-amount-label").textContent = labels[kind] || "金额（元）";
    q("#entry-shares-field").hidden = !["buy","sell"].includes(kind);
    q("#entry-fee-field").hidden = !["buy","sell"].includes(kind);
    q("#entry-market-value-field").hidden = !["buy","sell"].includes(kind);
    q("#entry-transaction-details").hidden = !["buy","sell"].includes(kind);
  };
  q("#entry-product").addEventListener("change",syncProduct);
  q("#entry-kind").addEventListener("change",syncKind);
  q("#confirm-entry").addEventListener("click",applyEntry);
  q("#cancel-entry").addEventListener("click",() => {
    q("#entry-dialog").close();
    q("#chat-result").textContent = "";
  });
  syncProduct();
  syncKind();
  if (!q("#entry-dialog").open) q("#entry-dialog").showModal();
}

async function applyEntry() {
  const optionalNumber = selector => q(selector).value === "" ? null : q(selector).value;
  const selectedProduct = q("#entry-product").value;
  const entry = {
    product_id:selectedProduct === "__new__" ? null : selectedProduct,
    product_name:q("#entry-product-name").value.trim(),
    platform:q("#entry-platform").value,
    asset_class:q("#entry-asset").value,
    source_code:q("#entry-code").value.trim() || null,
    event_date:q("#entry-date").value,
    kind:q("#entry-kind").value,
    amount_cny:optionalNumber("#entry-amount"),
    shares:optionalNumber("#entry-shares"),
    fee_cny:optionalNumber("#entry-fee") || "0",
    post_market_value_cny:optionalNumber("#entry-market-value"),
    note:q("#entry-note").value.trim() || null
  };
  if (!entry.product_name) return toast("请填写产品名称",true);
  if (!entry.event_date) return toast("请选择发生日期",true);
  if (entry.kind !== "remark" && entry.amount_cny === null) return toast("请填写金额",true);
  try {
    const result = await api("/api/conversations",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({user_id:S.user,message:q("#chat").value,apply:true,entry})
    });
    q("#entry-dialog").close();
    q("#chat-result").textContent = "";
    q("#chat").value = "";
    toast(`已写入 ${entry.product_name}，并保留原始导入记录`);
    await load();
  } catch (error) {
    toast(error.message,true);
  }
}

async function interpret() {
  try {
    if (!q("#chat").value.trim()) return toast("请先输入一条事实",true);
    const result = await api("/api/conversations",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({user_id:S.user,message:q("#chat").value,apply:false})
    });
    if (!result.parsed.product) return toast("没有识别到产品，请把产品名称放在句子开头",true);
    renderEntryDraft(result.parsed);
  } catch (error) {
    toast(error.message,true);
  }
}

function bindEvents() {
  q("#windows").addEventListener("click",event => {
    if (!event.target.dataset.window) return;
    S.window = event.target.dataset.window;
    qa("#windows button").forEach(button => button.classList.toggle("active",button === event.target));
  });
  q("#apply").addEventListener("click",() => { S.range=q("#snapshot-range").value; load(); });
  q("#filter").addEventListener("change",() => renderProducts(S.data));
  q("#platform-filter").addEventListener("change",() => renderProducts(S.data));
  q("#current-only").addEventListener("change",() => renderProducts(S.data));
  qa("th[data-key]").forEach(header => header.addEventListener("click",() => {
    S.desc = S.sort === header.dataset.key ? !S.desc : true;
    S.sort = header.dataset.key;
    renderProducts(S.data);
  }));
  qa("[data-close]").forEach(button => button.addEventListener("click",() => q(`#${button.dataset.close}`).close()));
  q("#refresh").addEventListener("click",refreshPublicData);
  q("#data-center-button").addEventListener("click",() => loadDataStatus(true));
  q("#interpret").addEventListener("click",() => interpret(false));
  q("#backup-button").addEventListener("click",async () => {
    try {
      const result = await api(`/api/backup?user_id=${encodeURIComponent(S.user)}`,{method:"POST"});
      toast(`备份已创建：${result.filename}`);
    } catch (error) { toast(error.message,true); }
  });
  q("#import-form").addEventListener("submit",async event => {
    event.preventDefault();
    const form = new FormData();
    form.append("user_id",S.user);
    form.append("holdings",q("#holdings-file").files[0]);
    if (q("#details-file").files[0]) form.append("details",q("#details-file").files[0]);
    try {
      const result = await api("/api/imports/alipay",{method:"POST",body:form});
      toast(`导入完成：${result.events} 条交易，报告日 ${result.report_date}`);
      await Promise.all([load(),loadDataStatus(false)]);
      event.target.reset();
    } catch (error) { toast(error.message,true); }
  });
  q("#switch-user").addEventListener("click",() => openUserDialog());
  q("#enter-user").addEventListener("click",() => selectUser(q("#user-picker").value));
  q("#cancel-user").addEventListener("click",() => q("#user-dialog").close());
  q("#user-dialog").addEventListener("cancel",event => {
    if (!S.user) event.preventDefault();
  });
  q("#create-user-form").addEventListener("submit",createUser);
}

function renderUserPickerMeta() {
  const user = S.users.find(item => item.id === q("#user-picker").value);
  qa(".user-card").forEach(card => {
    const selected = card.dataset.userId === user?.id;
    card.classList.toggle("selected", selected);
    card.setAttribute("aria-pressed", String(selected));
  });
  q("#user-picker-meta").textContent = user
    ? `${user.product_count} 个产品 · 最近数据 ${user.latest_report_date || "尚未导入"}`
    : "暂无用户，请先在下方创建。";
  q("#enter-user").disabled = !user;
}

async function loadUsers(selectedId=S.user) {
  const result = await api("/api/users");
  S.users = result.users;
  q("#user-cards").innerHTML = S.users.length
    ? S.users.map(user => `<button type="button" class="user-card" data-user-id="${esc(user.id)}" aria-pressed="false">
        <span class="user-avatar" style="background:${esc(user.avatar_color)}">${esc(user.avatar)}</span>
        <span><strong>${esc(user.display_name)}</strong><small>${esc(user.id)}</small></span>
      </button>`).join("")
    : `<div class="empty">暂无用户，请在下方创建。</div>`;
  q("#user-picker").value = S.users.some(user => user.id === selectedId) ? selectedId : (S.users[0]?.id || "");
  qa(".user-card").forEach(card => card.addEventListener("click",() => {
    q("#user-picker").value = card.dataset.userId;
    renderUserPickerMeta();
  }));
  renderUserPickerMeta();
}

async function openUserDialog() {
  try {
    await loadUsers();
    q("#cancel-user").hidden = !S.user;
    if (!q("#user-dialog").open) q("#user-dialog").showModal();
  } catch (error) {
    toast(error.message,true);
  }
}

async function selectUser(userId) {
  const user = S.users.find(item => item.id === userId);
  if (!user) return toast("请选择有效用户",true);
  qa("dialog").filter(dialog => dialog.id !== "user-dialog" && dialog.open).forEach(dialog => dialog.close());
  S.user = user.id;
  S.range = "";
  S.data = null;
  S.status = null;
  charts.clear();
  q("#asof").value = "";
  q("#filter").value = "";
  q("#platform-filter").value = "";
  q("#current-only").checked = true;
  q("#chat-result").textContent = "";
  q("#switch-user").innerHTML = `<span class="mini-avatar" style="background:${esc(user.avatar_color)}">${esc(user.avatar)}</span><span>${esc(user.display_name)}</span>`;
  q("#manual-user-context").textContent = `当前记录将写入 ${user.display_name} 的账本；系统优先匹配已有产品，确认后才会写入。`;
  q("#data-user-context").textContent = `当前维护 ${user.display_name} 的数据；上传、导入和公开数据刷新均限定在该用户。`;
  document.body.classList.add("user-selected");
  if (q("#user-dialog").open) q("#user-dialog").close();
  await load();
}

async function createUser(event) {
  event.preventDefault();
  try {
    const payload = {
      id:q("#new-user-id").value.trim(),
      display_name:q("#new-user-name").value.trim()
    };
    const user = await api("/api/users",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(payload)
    });
    event.target.reset();
    await loadUsers(user.id);
    toast(`用户 ${user.display_name} 已创建`);
    await selectUser(user.id);
  } catch (error) {
    toast(error.message,true);
  }
}

async function initialize() {
  bindEvents();
  await openUserDialog();
}

initialize();
