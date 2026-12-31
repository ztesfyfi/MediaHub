(() => {
  const $ = (id) => document.getElementById(id);
  const tokenKey = "mediahub_admin_token";
  function setupTabs() {
    const groups = {daily:["TVBox 稳定发布","接口来源池","处理日志"],import:["添加接口来源","批量导入接口来源","远程 TVBox 配置读取","配置文件预览解析"],uc:["UC 网盘分享资源库"]};
    const targets = {daily:$("tab-daily"),import:$("tab-import"),uc:$("tab-uc")};
    for (const panel of Array.from(document.querySelectorAll("body > section.panel"))) {
      const heading = panel.querySelector("h2");
      if (!heading) continue;
      const group = Object.keys(groups).find(key => groups[key].includes(heading.textContent.trim()));
      if (group) targets[group].appendChild(panel);
    }
    document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => {
      const selected = button.dataset.tab;
      document.querySelectorAll("[data-tab]").forEach(item => { const active = item === button; item.setAttribute("aria-selected", String(active)); item.classList.toggle("secondary", !active); });
      Object.entries(targets).forEach(([key,node]) => { node.hidden = key !== selected; });
    }));
  }
  setupTabs();
  const getToken = () => sessionStorage.getItem(tokenKey) || "";
  const setNotice = (message) => { $("notice").textContent = message || ""; };
  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: {"Content-Type":"application/json","X-Admin-Token":getToken(),...(options.headers || {})}
    });
    if (response.status === 401 || response.status === 503) throw new Error("管理员令牌无效或尚未在服务端配置");
    if (!response.ok) {
      let message = "请求失败 (" + response.status + ")";
      try { const body = await response.json(); message = body.detail || message; } catch (_) {}
      throw new Error(message);
    }
    if (response.status === 204) return null;
    return response.json();
  }
  function setToken() {
    const value = $("tokenInput").value.trim();
    if (!value) { setNotice("请先输入管理员令牌"); return; }
    sessionStorage.setItem(tokenKey, value);
    $("tokenInput").value = "";
    setNotice("已登录：管理员令牌保存在当前会话。");
    loadDashboard();
    loadSources();
    loadUCShareLibrary();
    loadSchedulerStatus();
    loadTaskHistory();
    loadPublishSnapshots();
    loadPublishStatus();
  }
  $("tokenButton").addEventListener("click", setToken);
  $("refreshButton").addEventListener("click", loadSources);
  $("statusFilter").addEventListener("change", loadSources);
  $("qualityTierFilter").addEventListener("change", loadSources);
  $("minScoreFilter").addEventListener("change", loadSources);
  $("checkedAfterFilter").addEventListener("change", loadSources);
  $("lastCheckFilter").addEventListener("change", loadSources);
  let pollTimer = null;
  function renderTask(task) {
    $("taskProgress").style.display = "block";
    $("taskProgressBar").style.width = (task.progress || 0) + "%";
    const state = {pending:"等待中", running:"处理中", done:"已完成", failed:"失败"}[task.status] || task.status;
    $("taskStatus").textContent = state + " · " + task.processed + "/" + task.total +
      "（" + (task.progress || 0) + "%）· " + (task.message || "");
    const log = $("taskLog");
    log.textContent = (task.logs || []).join("\n");
    log.scrollTop = log.scrollHeight;
  }
  async function loadSchedulerStatus() {
    try {
      const value = await api("/api/v1/scheduler");
      $("schedulerStatus").textContent = value.enabled
        ? "自动 L1 检测：已开启 · 每 " + value.interval_hours + " 小时 · 每轮最多 " + value.limit + " 个来源"
        : "自动 L1 检测：已关闭";
    } catch (error) {
      $("schedulerStatus").textContent = "自动检测设置读取失败：" + error.message;
    }
  }
  async function loadPublishStatus() {
    try {
      const [rows, publish] = await Promise.all([
        api("/api/v1/publish/snapshots?limit=1"),
        api("/api/v1/publish/status")
      ]);
      if (!rows.length) {
        $("pubVersion").textContent = "尚未发布";
        $("pubUrl").textContent = "";
        $("copyPubUrl").disabled = true;
        return;
      }
      const latest = rows[0];
      $("pubVersion").textContent = "当前版本：v" + latest.version + " · " +
        (latest.created_at ? new Date(latest.created_at).toLocaleString() : "时间未知");
      const url = publish.subscription_path ? location.origin + publish.subscription_path : "";
      $("pubUrl").textContent = url || "未配置 MEDIAHUB_PUBLISH_TOKEN";
      $("copyPubUrl").disabled = !url;
    } catch (error) {
      $("pubVersion").textContent = "读取失败：" + error.message;
      $("pubUrl").textContent = "";
      $("copyPubUrl").disabled = true;
    }
  }
  $("copyPubUrl").addEventListener("click", async () => {
    const value = $("pubUrl").textContent;
    if (!value.startsWith("http")) return;
    try {
      await navigator.clipboard.writeText(value);
      $("pubVersion").textContent += " · 已复制";
    } catch (_) {
      $("pubVersion").textContent = "复制失败，请手动选择订阅地址";
    }
  });

  async function loadDashboard() {
    try {
      const [publish, pool, scheduler, tasks] = await Promise.all([
        api("/api/v1/publish/status"), api("/api/v1/site-endpoints/summary"),
        api("/api/v1/scheduler"), api("/api/v1/tasks")
      ]);
      $("authStatus").textContent = "已登录";
      $("dashVersion").textContent = publish.version == null ? "未发布" : "v" + publish.version;
      $("dashPublishedAt").textContent = publish.created_at ? "发布时间：" + new Date(publish.created_at).toLocaleString() : "尚无发布快照";
      $("dashPreferred").textContent = pool.healthy ?? 0;
      $("dashWatch").textContent = pool.degraded ?? 0;
      $("dashQuarantined").textContent = pool.quarantined ?? "—";
      $("dashTotal").textContent = pool.total ?? "—";
      $("dashScheduler").textContent = scheduler.enabled ? "已开启" : "已关闭";
      const last = tasks.find(task => task.kind === "probe-all");
      $("dashLastProbe").textContent = last ? "最近批量检测：" + ({done:"完成",failed:"失败",running:"进行中",pending:"等待中"}[last.status] || last.status) + " · " + new Date(((last.finished_at || last.started_at || last.created_at) || Date.now() / 1000) * 1000).toLocaleString() : "暂无批量检测记录";
      const fullUrl = publish.subscription_path ? location.origin + publish.subscription_path : "未配置 MEDIAHUB_PUBLISH_TOKEN";
      $("subscriptionUrl").textContent = fullUrl;
      $("publishSubscriptionUrl").textContent = fullUrl;
      $("publishPreflight").textContent = "本次预计发布 " + publish.eligible_count + " 个已通过 L2 的站点；最近 L1 失败 " + publish.recent_l1_failures + " 个。";
      $("publishPreflight").className = publish.recent_l1_failures > 0 ? "notice tier-failed" : "muted";
      $("dashboardNotice").textContent = "自动检测：每 " + scheduler.interval_hours + " 小时执行一轮；当前批次上限 " + scheduler.limit + "。";
    } catch (error) {
      $("authStatus").textContent = "未登录 / 认证失败";
      $("dashboardNotice").textContent = "状态读取失败：" + error.message;
    }
  }
  $("dashboardRefresh").addEventListener("click", loadDashboard);
  $("copySubscription").addEventListener("click", () => {
    const value = $("subscriptionUrl").textContent;
    if (value.startsWith("http")) navigator.clipboard.writeText(value).then(() => $("dashboardNotice").textContent = "订阅地址已复制。").catch(() => $("dashboardNotice").textContent = "复制失败，请手动选择地址。");
  });
  $("copyPublishUrl").addEventListener("click", () => {
    const value = $("publishSubscriptionUrl").textContent;
    if (value.startsWith("http")) navigator.clipboard.writeText(value).then(() => $("publishResult").textContent = "订阅地址已复制。").catch(() => $("publishResult").textContent = "复制失败，请手动选择地址。");
  });
  async function loadTaskHistory() {
    const holder = $("taskHistory");
    try {
      const rows = await api("/api/v1/tasks");
      if (!rows.length) { holder.textContent = "暂无历史任务"; return; }
      holder.replaceChildren();
      const table = document.createElement("table");
      table.innerHTML = "<thead><tr><th>任务</th><th>状态</th><th>进度</th><th>结果</th><th>操作</th></tr></thead>";
      const body = document.createElement("tbody");
      for (const task of rows.slice(0, 20)) {
        const tr = document.createElement("tr");
        const kind = document.createElement("td"); kind.textContent = task.kind; tr.appendChild(kind);
        const state = document.createElement("td");
        state.textContent = ({pending:"等待中",running:"处理中",done:"已完成",failed:"中断/失败"})[task.status] || task.status;
        tr.appendChild(state);
        const progress = document.createElement("td"); progress.textContent = task.processed + "/" + task.total; tr.appendChild(progress);
        const result = document.createElement("td"); result.textContent = task.message || ("成功 " + task.success + " / 失败 " + task.failed); tr.appendChild(result);
        const action = document.createElement("td");
        const view = document.createElement("button"); view.className = "secondary"; view.style.width = "auto"; view.textContent = "查看日志";
        view.addEventListener("click", async () => {
          try { renderTask(await api("/api/v1/tasks/" + task.id)); }
          catch (error) { $("probeResult").textContent = "任务读取失败：" + error.message; }
        });
        action.appendChild(view); tr.appendChild(action); body.appendChild(tr);
      }
      table.appendChild(body); holder.appendChild(table);
    } catch (error) { holder.textContent = "任务历史读取失败：" + error.message; }
  }
  function pollTask(taskId) {
    if (pollTimer) clearInterval(pollTimer);
    const tick = async () => {
      try {
        const task = await api("/api/v1/tasks/" + taskId);
        renderTask(task);
        if (task.status === "done" || task.status === "failed") {
          clearInterval(pollTimer); pollTimer = null;
          $("probeAllButton").disabled = false;
          $("probeResult").textContent = task.message || "处理完成";
          loadSources();
          loadTaskHistory();
        }
      } catch (error) {
        clearInterval(pollTimer); pollTimer = null;
        $("probeAllButton").disabled = false;
        $("probeResult").textContent = "进度查询失败：" + error.message;
      }
    };
    tick();
    pollTimer = setInterval(tick, 900);
  }
  async function probeFilteredSources(failOnly = false) {
    const output = $("probeResult");
    const buttons = [$("probeFilteredButton"), $("probeFailedButton")];
    buttons.forEach(button => button.disabled = true);
    output.textContent = "正在读取筛选来源…";
    try {
      const params = new URLSearchParams({limit:"200",offset:"0"});
      if ($("statusFilter").value) params.set("status", $("statusFilter").value);
      if ($("qualityTierFilter").value) params.set("quality_tier", $("qualityTierFilter").value);
      if ($("minScoreFilter").value) params.set("min_score", $("minScoreFilter").value);
      if ($("checkedAfterFilter").value) params.set("checked_after", $("checkedAfterFilter").value + "T00:00:00Z");
      if (failOnly) params.set("last_check_status", "fail");
      else if ($("lastCheckFilter").value) params.set("last_check_status", $("lastCheckFilter").value);
      const rows = [];
      let offset = 0;
      while (true) {
        params.set("offset", String(offset));
        const page = await api("/api/v1/sources?" + params.toString());
        rows.push(...page);
        if (page.length < 200) break;
        offset += page.length;
      }
      if (!rows.length) { output.textContent = failOnly ? "当前没有检测失败的来源。" : "当前筛选条件下没有来源。"; return; }
      let passed = 0, failed = 0;
      for (let index = 0; index < rows.length; index++) {
        const row = rows[index];
        output.textContent = "正在检测 " + (index + 1) + "/" + rows.length + "：" + row.name;
        try {
          const result = await api("/api/v1/sources/" + row.id + "/probe?level=L1", {method:"POST"});
          if (result.status === "ok") passed++; else failed++;
        } catch (_) { failed++; }
      }
      output.textContent = "筛选检测完成：成功 " + passed + " 个，失败 " + failed + " 个。";
      await loadSources();
      await loadDashboard();
    } catch (error) {
      output.textContent = "筛选检测失败：" + error.message;
    } finally {
      buttons.forEach(button => button.disabled = false);
    }
  }
  $("probeFilteredButton").addEventListener("click", () => probeFilteredSources(false));
  $("probeFailedButton").addEventListener("click", () => probeFilteredSources(true));
  $("bulkSourceApply").addEventListener("click", async () => {
    const ids = Array.from(document.querySelectorAll("#sourceList input[data-source-select]:checked")).map(box => Number(box.dataset.sourceSelect));
    if (!ids.length) { $("probeResult").textContent = "请先勾选要处理的来源。"; return; }
    const action = $("bulkSourceAction").value;
    const labels = {enable:"启用",quarantine:"隔离",delete:"删除"};
    if (!window.confirm("确认批量" + labels[action] + " " + ids.length + " 个来源？")) return;
    const button = $("bulkSourceApply"); button.disabled = true;
    try {
      const result = await api("/api/v1/sources/bulk-action", {method:"POST", body:JSON.stringify({action,ids})});
      $("probeResult").textContent = "批量操作完成：" + labels[action] + " " + (result.updated + result.deleted) + " 个，缺失 " + result.missing_ids.length + " 个。";
      loadSources();
    } catch (error) { $("probeResult").textContent = "批量操作失败：" + error.message; }
    finally { button.disabled = false; }
  });
  $("taskHistoryRefresh").addEventListener("click", loadTaskHistory);
  $("loadMoreSources").addEventListener("click", () => loadSources(false));
  $("probeAllButton").addEventListener("click", async () => {
    const button = $("probeAllButton");
    const output = $("probeResult");
    button.disabled = true; output.textContent = "正在提交批量检测任务……";
    try {
      const started = await api("/api/v1/sources/probe-all?level=L1", {method:"POST"});
      output.textContent = "任务已提交，正在处理……";
      pollTask(started.task_id);
    } catch (error) {
      button.disabled = false;
      output.textContent = "批量检测失败：" + error.message;
    }
  });
  $("logRefreshButton").addEventListener("click", async () => {
    const holder = $("processLog");
    holder.textContent = "正在读取日志……";
    try {
      const result = await api("/api/v1/logs?limit=200");
      holder.textContent = result.items.length ? result.items.join("\n") : "暂无处理日志。";
      holder.scrollTop = holder.scrollHeight;
    } catch (error) { holder.textContent = "日志读取失败：" + error.message; }
  });
  $("sourceForm").addEventListener("submit", async (event) => {
    event.preventDefault(); setNotice("");
    try {
      await api("/api/v1/sources", {method:"POST", body:JSON.stringify({
        name:$("name").value.trim(), source_type:$("sourceType").value,
        url:$("url").value.trim(), source_group:$("group").value.trim() || null
      })});
      $("sourceForm").reset(); setNotice("已加入候选池。"); loadSources();
    } catch (error) { setNotice(error.message); }
  });
  $("bulkSourceButton").addEventListener("click", async () => {
    const button = $("bulkSourceButton");
    const output = $("bulkSourceResult");
    const content = $("bulkSourceText").value;
    if (!content.trim()) { output.textContent = "请先粘贴来源清单。"; return; }
    button.disabled = true; output.textContent = "正在校验并导入……";
    try {
      const result = await api("/api/v1/sources/import-text", {
        method:"POST",
        body:JSON.stringify({
          content,
          source_type:$("bulkSourceType").value,
          source_group:$("bulkSourceGroup").value.trim() || null
        })
      });
      output.replaceChildren();
      const summary = document.createElement("p");
      summary.textContent = result.message;
      output.appendChild(summary);
      if (result.errors && result.errors.length) {
        const details = document.createElement("details");
        const summaryLabel = document.createElement("summary");
        summaryLabel.textContent = "查看异常明细（最多显示 100 条）";
        const list = document.createElement("ul");
        for (const item of result.errors) {
          const li = document.createElement("li");
          li.textContent = "第 " + item.line + " 行：" + item.message + " · " + item.value;
          list.appendChild(li);
        }
        details.append(summaryLabel, list); output.appendChild(details);
      }
      loadSources();
    } catch (error) { output.textContent = "导入失败：" + error.message; }
    finally { button.disabled = false; }
  });
  $("remotePreviewButton").addEventListener("click", async () => {
    const output = $("remotePreviewResult");
    output.textContent = "正在模拟 TVBox 请求并安全读取……";
    try {
      const result = await api("/api/v1/imports/remote-preview", {method:"POST", body:JSON.stringify({
        url:$("remoteUrl").value.trim()
      })});
      output.replaceChildren();
      const fetchInfo = document.createElement("p"); fetchInfo.className = "muted";
      fetchInfo.textContent = "HTTP " + result.fetch.status_code + " · " + result.fetch.content_type +
        " · " + result.fetch.content_length + " 字节 · 最终地址：" + result.fetch.final_url +
        " · 重定向：" + result.fetch.redirects.length;
      output.appendChild(fetchInfo);
      const preview = result.preview;
      const summary = document.createElement("div"); summary.className = "summary";
      for (const label of ["格式：" + preview.detected_format, "类型：" + preview.detected_type,
        "站点：" + preview.site_count, "解析接口：" + preview.section_counts.parses,
        "直播源：" + preview.section_counts.lives, "规则：" + preview.section_counts.rules]) {
        const chip = document.createElement("span"); chip.className = "chip";
        chip.textContent = label; summary.appendChild(chip);
      }
      output.appendChild(summary);
      const fields = document.createElement("p"); fields.className = "muted";
      fields.textContent = "识别字段：" + preview.top_level_fields.join("、") +
        "。配置 SHA-256：" + preview.content_sha256;
      output.appendChild(fields);
      if (preview.sites.length) {
        const table = document.createElement("table");
        const head = document.createElement("thead");
        head.innerHTML = "<tr><th>站点名称</th><th>API 类型</th><th>API / 插件标识</th><th>能力</th></tr>";
        table.appendChild(head);
        const body = document.createElement("tbody");
        for (const site of preview.sites) {
          const tr = document.createElement("tr");
          const capability = (site.searchable ? "搜索 " : "") + (site.quickSearch ? "快速搜索 " : "") +
            (site.filterable ? "筛选 " : "") + (site.jar_present ? "含 JAR " : "") +
            (site.ext_present ? "含 ext" : "");
          for (const value of [site.name, site.api_kind, site.api, capability]) {
            const td = document.createElement("td"); td.textContent = value || "—"; tr.appendChild(td);
          }
          body.appendChild(tr);
        }
        table.appendChild(body); output.appendChild(table);
      }
      const warning = document.createElement("p"); warning.className = "muted";
      warning.textContent = preview.message; output.appendChild(warning);
      const addButton = document.createElement("button");
      addButton.type = "button"; addButton.textContent = "将此配置加入候选来源池";
      addButton.style.width = "auto"; addButton.style.marginTop = "8px";
      addButton.addEventListener("click", async () => {
        addButton.disabled = true; addButton.textContent = "正在加入…";
        try {
          const finalUrl = result.fetch.final_url;
          const host = new URL(finalUrl).hostname;
          await api("/api/v1/sources", {
            method:"POST",
            body:JSON.stringify({
              name:"远程配置 · " + host,
              source_type:"tvbox_config",
              url:finalUrl,
              source_group:"远程预览"
            })
          });
          addButton.textContent = "已加入候选池";
          $("probeResult").textContent = "远程配置已加入候选来源池，尚未自动启用或发布。";
          loadSources();
        } catch (error) {
          addButton.disabled = false;
          addButton.textContent = "将此配置加入候选来源池";
          warning.textContent = "加入失败：" + error.message;
        }
      });
      output.appendChild(addButton);
    } catch (error) {
      output.textContent = "远程读取失败：" + error.message;
    }
  });

  $("previewButton").addEventListener("click", async () => {
    const output = $("previewResult");
    output.textContent = "正在解析……";
    try {
      const result = await api("/api/v1/imports/preview", {method:"POST", body:JSON.stringify({
        filename:$("configFilename").value.trim() || null,
        content:$("configContent").value
      })});
      output.replaceChildren();
      const summary = document.createElement("div"); summary.className = "summary";
      for (const label of [
        "格式：" + result.detected_format,
        "类型：" + result.detected_type,
        "识别站点：" + result.site_count,
        "发现 URL：" + result.discovered_urls.length
      ]) {
        const chip = document.createElement("span"); chip.className = "chip"; chip.textContent = label; summary.appendChild(chip);
      }
      output.appendChild(summary);
      const message = document.createElement("p"); message.className = "muted";
      message.textContent = result.message; output.appendChild(message);
      if (result.sites.length) {
        const table = document.createElement("table");
        const head = document.createElement("thead");
        head.innerHTML = "<tr><th>站点名称</th><th>类型</th><th>API 地址</th><th>能力/依赖</th></tr>";
        table.appendChild(head);
        const body = document.createElement("tbody");
        for (const site of result.sites) {
          const tr = document.createElement("tr");
          for (const value of [
            site.name,
            String(site.type),
            site.api,
            (site.searchable ? "搜索 " : "") + (site.quickSearch ? "快速搜索 " : "") +
              (site.filterable ? "筛选 " : "") + (site.jar_present ? "含 JAR " : "") +
              (site.ext_present ? "含 ext" : "")
          ]) {
            const td = document.createElement("td"); td.textContent = value || "—"; tr.appendChild(td);
          }
          body.appendChild(tr);
        }
        table.appendChild(body); output.appendChild(table);
      } else {
        const empty = document.createElement("p"); empty.className = "muted";
        empty.textContent = "没有识别到标准 sites 列表。发现的公开 URL：" + (result.discovered_urls.join("、") || "无");
        output.appendChild(empty);
      }
    } catch (error) {
      output.textContent = "解析失败：" + error.message;
    }
  });
  $("clearPreviewButton").addEventListener("click", () => {
    $("configFilename").value = ""; $("configContent").value = ""; $("previewResult").replaceChildren();
  });
  let sourceOffset = 0;
  const sourcePageSize = 50;
  async function loadSources(reset = true) {
    const holder = $("sourceList");
    if (reset) { sourceOffset = 0; holder.className = "empty"; holder.textContent = "正在加载……"; $("loadMoreSources").style.display = "none"; }
    try {
      const params = new URLSearchParams({limit:String(sourcePageSize),offset:String(sourceOffset)});
      if ($("statusFilter").value) params.set("status", $("statusFilter").value);
      if ($("qualityTierFilter").value) params.set("quality_tier", $("qualityTierFilter").value);
      if ($("minScoreFilter").value) params.set("min_score", $("minScoreFilter").value);
      if ($("checkedAfterFilter").value) params.set("checked_after", $("checkedAfterFilter").value + "T00:00:00Z");
      if ($("lastCheckFilter").value) params.set("last_check_status", $("lastCheckFilter").value);
      const rows = await api("/api/v1/sources?" + params.toString());
      const counts = {"优选":0,"观察":0,"待复检":0,"淘汰":0,"unrated":0};
      rows.sort((a,b) => Number(b.status === "quarantined" || b.last_check_status === "fail") - Number(a.status === "quarantined" || a.last_check_status === "fail") || new Date(b.last_checked_at || 0) - new Date(a.last_checked_at || 0));
      rows.forEach(row => { counts[row.quality_tier || "unrated"] = (counts[row.quality_tier || "unrated"] || 0) + 1; });
      $("qualitySummary").textContent = "当前列表质量分层：优选 " + counts["优选"] + " · 观察 " + counts["观察"] + " · 待复检 " + counts["待复检"] + " · 淘汰 " + counts["淘汰"] + " · 未评分 " + counts.unrated + "。需执行 L2 才能进入优选池。";
      if (!rows.length) { if (reset) holder.textContent = "暂无来源。可以从上方添加接口或配置地址。"; $("loadMoreSources").style.display = "none"; return; }
      let table = reset ? document.createElement("table") : holder.querySelector("table");
      if (!table) table = document.createElement("table");
      if (reset) {
        const head = document.createElement("thead");
        head.innerHTML = "<tr><th><input id='selectAllSources' type='checkbox' aria-label='全选当前列表'></th><th>名称</th><th>类型</th><th class='hide-mobile'>地址</th><th>状态</th><th>质量分</th><th>质量层级</th><th>最近检测</th><th>操作</th></tr>";
        table.appendChild(head);
      }
      let body = table.querySelector("tbody");
      if (!body) { body = document.createElement("tbody"); table.appendChild(body); }
      for (const row of rows) {
        const tr = document.createElement("tr");
        const selectCell = document.createElement("td");
        const selectBox = document.createElement("input");
        selectBox.type = "checkbox"; selectBox.dataset.sourceSelect = String(row.id);
        selectBox.setAttribute("aria-label", "选择 " + row.name);
        selectCell.appendChild(selectBox); tr.appendChild(selectCell);
        for (const value of [row.name,row.source_type,row.url,row.status, row.quality_score == null ? "—" : String(row.quality_score), row.quality_tier || "未评分"]) {
          const td = document.createElement("td"); td.textContent = value || "—";
          if (value === row.url) td.className = "hide-mobile";
          if (row.quality_score != null && value === String(row.quality_score)) td.className = row.quality_score >= 80 ? "tier-preferred" : row.quality_score >= 60 ? "tier-watch" : "tier-failed";
          if (value === "优选") td.className = "tier-preferred";
          if (value === "观察" || value === "待复检") td.className = "tier-watch";
          if (value === "淘汰" || row.status === "quarantined" && value === row.status) td.className = "tier-failed";
          tr.appendChild(td);
        }
        const checkTd = document.createElement("td");
        checkTd.textContent = (row.last_check_status || "未检测") + (row.last_checked_at ? " · " + new Date(row.last_checked_at).toLocaleString() : "");
        tr.appendChild(checkTd);
        const action = document.createElement("td"); action.className = "source-actions";
        const probeBtn = document.createElement("button");
        probeBtn.className = "secondary"; probeBtn.textContent = "检测";
        probeBtn.style.marginRight = "6px";
        probeBtn.addEventListener("click", async () => {
          probeBtn.disabled = true; probeBtn.textContent = "检测中…";
          try {
            const result = await api("/api/v1/sources/" + row.id + "/probe?level=L1", {method:"POST"});
            $("probeResult").textContent = row.name + "：" + result.status + " · HTTP " + result.http_status +
              " · " + result.response_ms + "ms · " + result.message + "（" + (result.site_count || 0) + " 站点）";
            loadSources();
          } catch (error) { $("probeResult").textContent = "检测失败：" + error.message; }
          finally { probeBtn.disabled = false; probeBtn.textContent = "检测"; }
        });
        action.appendChild(probeBtn);
        const enableBtn = document.createElement("button"); enableBtn.className = "secondary"; enableBtn.textContent = "启用";
        enableBtn.disabled = row.status !== "quarantined" && row.status !== "disabled" && row.enabled !== false;
        enableBtn.addEventListener("click", async () => {
          enableBtn.disabled = true;
          try { await api("/api/v1/sources/" + row.id, {method:"PATCH",body:JSON.stringify({status:"candidate"})}); await loadSources(); }
          catch(error) { $("probeResult").textContent = "启用失败：" + error.message; enableBtn.disabled = false; }
        });
        action.appendChild(enableBtn);
        const quarantineBtn = document.createElement("button"); quarantineBtn.className = "secondary"; quarantineBtn.textContent = "隔离";
        quarantineBtn.disabled = row.status === "quarantined";
        quarantineBtn.addEventListener("click", async () => {
          quarantineBtn.disabled = true;
          try { await api("/api/v1/sources/" + row.id, {method:"PATCH",body:JSON.stringify({status:"quarantined"})}); await loadSources(); }
          catch(error) { $("probeResult").textContent = "隔离失败：" + error.message; quarantineBtn.disabled = false; }
        });
        action.appendChild(quarantineBtn);
        if (row.status !== "active" && row.quality_tier === "优选") {
          const approve = document.createElement("button"); approve.textContent = "加入正式池";
          approve.addEventListener("click", async () => {
            if (!window.confirm("确认将“" + row.name + "”加入正式输出池？")) return;
            try { await api("/api/v1/sources/" + row.id + "/promote", {method:"POST"}); loadSources(); }
            catch (error) { window.alert(error.message); }
          });
          action.appendChild(approve);
        }
        if (row.status !== "disabled") {
          const button = document.createElement("button"); button.className = "secondary"; button.textContent = "停用";
          button.addEventListener("click", async () => {
            if (!window.confirm("停用来源“" + row.name + "”？")) return;
            try { await api("/api/v1/sources/" + row.id, {method:"DELETE"}); loadSources(); }
            catch (error) { window.alert(error.message); }
          });
          action.appendChild(button);
        }
        tr.appendChild(action); body.appendChild(tr);
      }
      sourceOffset += rows.length;
      holder.className = ""; if (reset) holder.replaceChildren(table);
      $("loadMoreSources").style.display = rows.length === sourcePageSize ? "block" : "none";
      const selectAll = $("selectAllSources");
      if (selectAll && !selectAll.dataset.bound) {
        selectAll.dataset.bound = "1";
        selectAll.addEventListener("change", (event) => {
          holder.querySelectorAll("input[data-source-select]").forEach(box => { box.checked = event.target.checked; });
        });
      }
    } catch (error) {
      holder.className = "empty"; holder.textContent = error.message + "。点击右上角“设置管理员令牌”。";
    }
  }

  async function loadUCShareLibrary() {
    const holder = $("ucShareList");
    try {
      const params = new URLSearchParams({limit:"500"});
      if ($("ucSearch").value.trim()) params.set("q", $("ucSearch").value.trim());
      if ($("ucQualityFilter").value) params.set("quality", $("ucQualityFilter").value);
      if ($("ucEvidenceFilter").value) params.set("evidence", $("ucEvidenceFilter").value);
      const [rows, summary] = await Promise.all([
        api("/api/v1/uc/shares?" + params.toString()),
        api("/api/v1/uc/shares/summary")
      ]);
      $("ucSummary").textContent = "总计 " + summary.total + " · 候选 " + summary.by_status.candidate +
        " · 可用 " + summary.by_status.available + " · 4K 标记 " + summary.by_quality["4K"] +
        " · 已验证 4K " + summary.verified_4k;
      holder.replaceChildren();
      if (!rows.length) { holder.className="empty"; holder.textContent="没有匹配的 UC 分享记录。"; return; }
      const table=document.createElement("table");
      const head=document.createElement("thead");
      head.innerHTML="<tr><th>名称 / 文件</th><th>清晰度 / 证据</th><th>大小</th><th>状态</th><th>操作</th></tr>";
      table.appendChild(head);
      const body=document.createElement("tbody");
      for(const row of rows){
        const tr=document.createElement("tr");
        const values=[
          (row.title || "未命名") + (row.file_name ? "\n"+row.file_name : "") + "\nID: "+row.share_id,
          row.quality_label+" / "+({unverified:"未验证",filename_hint:"文件名线索",metadata_verified:"元数据确认",playback_verified:"播放验证"}[row.quality_evidence] || row.quality_evidence),
          row.file_size_bytes == null ? "未记录" : (row.file_size_bytes/1024**3).toFixed(2)+" GB",
          row.status
        ];
        for(const value of values){const td=document.createElement("td");td.textContent=value;tr.appendChild(td);}
        const action=document.createElement("td");
        const open=document.createElement("a");open.href=row.share_url;open.target="_blank";open.rel="noopener noreferrer";open.textContent="打开分享";action.appendChild(open);
        const edit=document.createElement("button");edit.className="secondary";edit.style.width="auto";edit.style.marginLeft="6px";edit.textContent="编辑";
        edit.addEventListener("click",async()=>{
          const fileName=window.prompt("文件名（留空表示未记录）",row.file_name||""); if(fileName===null)return;
          const sizeText=window.prompt("文件大小（GB，可留空）",row.file_size_bytes==null?"":String((row.file_size_bytes/1024**3).toFixed(3))); if(sizeText===null)return;
          const quality=window.prompt("清晰度：4K / 1080P / 720P / 未知",row.quality_label); if(quality===null)return;
          const evidence=window.prompt("证据：unverified / filename_hint / metadata_verified / playback_verified",row.quality_evidence); if(evidence===null)return;
          const state=window.prompt("状态：candidate / available / invalid / archived",row.status); if(state===null)return;
          const notes=window.prompt("备注",row.notes||""); if(notes===null)return;
          const size=sizeText.trim()===""?null:Number(sizeText);
          if(size!==null && (!Number.isFinite(size)||size<0)){window.alert("文件大小必须是非负数字");return;}
          try{
            await api("/api/v1/uc/shares/"+row.id,{method:"PATCH",body:JSON.stringify({
              file_name:fileName.trim()||null,file_size_bytes:size===null?null:Math.round(size*1024**3),
              quality_label:quality.trim(),quality_evidence:evidence.trim(),status:state.trim(),notes:notes.trim()||null
            })});
            $("ucResult").textContent="资源元数据已更新。";loadUCShareLibrary();
          }catch(error){$("ucResult").textContent="更新失败："+error.message;}
        });
        action.appendChild(edit);
        const remove=document.createElement("button");remove.className="secondary";remove.style.width="auto";remove.style.marginLeft="6px";remove.textContent="删除";
        remove.addEventListener("click",async()=>{
          if(!window.confirm("从资源库删除这条分享记录？不会删除 UC 网盘中的文件。"))return;
          try{await api("/api/v1/uc/shares/"+row.id,{method:"DELETE"});loadUCShareLibrary();}
          catch(error){$("ucResult").textContent="删除失败："+error.message;}
        });
        action.appendChild(remove);tr.appendChild(action);body.appendChild(tr);
      }
      table.appendChild(body);holder.className="";holder.replaceChildren(table);
    }catch(error){holder.className="empty";holder.textContent="UC 资源库加载失败："+error.message;}
  }
  $("ucImportButton").addEventListener("click",async()=>{
    const button=$("ucImportButton"),output=$("ucResult");
    if(!$("ucShareText").value.trim()){output.textContent="请先粘贴 UC 分享链接。";return;}
    button.disabled=true;button.textContent="导入中…";
    try{
      const result=await api("/api/v1/uc/shares/import-text",{method:"POST",body:JSON.stringify({content:$("ucShareText").value})});
      output.textContent=result.message+(result.errors.length?"；首条异常："+result.errors[0].message:"");
      loadUCShareLibrary();
    }catch(error){output.textContent="导入失败："+error.message;}
    finally{button.disabled=false;button.textContent="导入 UC 分享";}
  });
  $("ucRefreshButton").addEventListener("click",loadUCShareLibrary);
  $("ucSearch").addEventListener("change",loadUCShareLibrary);
  $("ucQualityFilter").addEventListener("change",loadUCShareLibrary);
  $("ucEvidenceFilter").addEventListener("change",loadUCShareLibrary);

  async function loadPublishSnapshots() {
    const holder=$("publishSnapshots");
    try {
      const rows=await api("/api/v1/publish/snapshots?limit=30");
      holder.replaceChildren();
      if(!rows.length){holder.className="empty";holder.textContent="尚无发布快照，请先生成第一版。";return;}
      holder.className="";
      const table=document.createElement("table");
      table.innerHTML="<thead><tr><th>版本</th><th>来源数</th><th>SHA-256</th><th>创建时间</th><th>操作</th></tr></thead>";
      const body=document.createElement("tbody");
      for(const row of rows){
        const tr=document.createElement("tr");
        for(const value of ["v"+row.version,row.source_count,row.sha256.slice(0,16)+"…",new Date(row.created_at).toLocaleString()]){
          const td=document.createElement("td");td.textContent=value;tr.appendChild(td);
        }
        const td=document.createElement("td");
        const rollback=document.createElement("button");rollback.className="secondary";rollback.style.width="auto";rollback.textContent="回滚到此版";
        rollback.addEventListener("click",async()=>{
          if(!window.confirm("将历史版本 v"+row.version+" 作为新版本重新发布？"))return;
          try{const result=await api("/api/v1/publish/rollback/"+row.id,{method:"POST"});await loadPublishStatus();$("publishResult").textContent="已创建回滚版本 v"+result.version+"。订阅地址："+$("pubUrl").textContent;loadPublishSnapshots();loadDashboard();}
          catch(error){$("publishResult").textContent="回滚失败："+error.message;}
        });
        td.appendChild(rollback);tr.appendChild(td);body.appendChild(tr);
      }
      table.appendChild(body);holder.appendChild(table);
    }catch(error){holder.className="empty";holder.textContent="发布历史加载失败："+error.message;}
  }
  $("publishCreateButton").addEventListener("click",async()=>{
    const button=$("publishCreateButton");
    try {
      const status=await api("/api/v1/publish/status");
      const failedCount=Number(status.recent_l1_failures || 0);
      if(failedCount>0 && !window.confirm("检测到 "+failedCount+" 个最近 L1 失败的站点。它们不会进入本次健康发布快照，仍要继续发布吗？"))return;
      button.disabled=true;button.textContent="生成中…";
      const result=await api("/api/v1/publish/snapshot",{method:"POST"});
      await loadPublishStatus();
      const subscriptionUrl = $("pubUrl").textContent;
      $("publishResult").textContent = "发布成功：v" + result.version + "，收录 " + result.source_count + " 个站点。" +
        (subscriptionUrl.startsWith("http") ? " 订阅地址：" + subscriptionUrl : "（" + subscriptionUrl + "）");
      loadPublishSnapshots();loadDashboard();
    } catch(error){$("publishResult").textContent="发布失败："+error.message;}
    finally{button.disabled=false;button.textContent="一键生成并发布最新快照";}
  });
  $("publishRefreshButton").addEventListener("click",loadPublishSnapshots);



  const roleNames = {admin:"管理员",operator:"运维人员",publisher:"发布人员",viewer:"只读人员"};
  async function loadRbacUsers() {
    const holder = $("rbacUsers");
    try {
      const users = await api("/api/v1/admin/users");
      holder.replaceChildren();
      if (!users.length) { holder.className = "empty"; holder.textContent = "尚未创建独立账号。"; return; }
      const table = document.createElement("table");
      table.innerHTML = "<thead><tr><th>用户名</th><th>角色</th><th>状态</th><th>操作</th></tr></thead>";
      const body = document.createElement("tbody");
      for (const user of users) {
        const tr = document.createElement("tr");
        for (const value of [user.username, roleNames[user.role] || user.role, user.is_active ? "启用" : "已停用"]) {
          const td = document.createElement("td"); td.textContent = value; tr.appendChild(td);
        }
        const actions = document.createElement("td");
        const role = document.createElement("select");
        for (const [value,label] of Object.entries(roleNames)) {
          const option = document.createElement("option"); option.value = value; option.textContent = label; role.appendChild(option);
        }
        role.value = user.role; role.style.width = "auto";
        role.addEventListener("change", async () => {
          try { await api("/api/v1/admin/users/" + user.id + "/role", {method:"PATCH",body:JSON.stringify({role:role.value})}); $("rbacNotice").textContent = "角色已更新。"; await loadRbacUsers(); }
          catch (error) { $("rbacNotice").textContent = error.message; role.value = user.role; }
        });
        actions.appendChild(role);
        const rotate = document.createElement("button"); rotate.className="secondary"; rotate.style.width="auto"; rotate.style.marginLeft="6px"; rotate.textContent="重置令牌";
        rotate.addEventListener("click", async () => {
          if (!window.confirm("重置 " + user.username + " 的令牌？旧令牌将立即失效。")) return;
          try { const result=await api("/api/v1/admin/users/"+user.id+"/token/rotate",{method:"POST"}); $("rbacNotice").textContent="新令牌（仅显示一次）：" + result.api_token; }
          catch(error){ $("rbacNotice").textContent=error.message; }
        });
        actions.appendChild(rotate);
        if (!user.is_active) {
          const activate = document.createElement("button"); activate.className="secondary"; activate.style.width="auto"; activate.style.marginLeft="6px"; activate.textContent="恢复";
          activate.addEventListener("click", async () => {
            try { await api("/api/v1/admin/users/"+user.id+"/activate",{method:"POST"}); $("rbacNotice").textContent="账号已恢复。"; await loadRbacUsers(); }
            catch(error){ $("rbacNotice").textContent=error.message; }
          });
          actions.appendChild(activate);
        }
        if (user.is_active) {
          const revoke = document.createElement("button"); revoke.className="secondary"; revoke.style.width="auto"; revoke.style.marginLeft="6px"; revoke.textContent="停用";
          revoke.addEventListener("click", async () => {
            if (!window.confirm("立即停用账号 " + user.username + "？")) return;
            try { await api("/api/v1/admin/users/"+user.id+"/revoke",{method:"POST"}); $("rbacNotice").textContent="账号已停用。"; await loadRbacUsers(); }
            catch(error){ $("rbacNotice").textContent=error.message; }
          });
          actions.appendChild(revoke);
        }
        tr.appendChild(actions); body.appendChild(tr);
      }
      table.appendChild(body); holder.className=""; holder.appendChild(table);
    } catch (error) { holder.className="empty"; holder.textContent="账号管理仅对管理员开放：" + error.message; }
  }
  $("rbacCreateButton").addEventListener("click", async () => {
    const username=$("rbacUsername").value.trim(), role=$("rbacRole").value;
    if (!username) { $("rbacNotice").textContent="请填写用户名。"; return; }
    try {
      const result=await api("/api/v1/admin/users",{method:"POST",body:JSON.stringify({username,role})});
      $("rbacUsername").value="";
      $("rbacNotice").textContent="账号创建成功。请立即保存一次性令牌：" + result.api_token;
      await loadRbacUsers();
    } catch(error) { $("rbacNotice").textContent="创建失败："+error.message; }
  });

  if (getToken()) { setNotice("已登录：当前会话已保存管理员令牌。"); loadPublishStatus(); loadDashboard(); loadSources(); loadUCShareLibrary(); loadPublishSnapshots(); loadSchedulerStatus(); loadTaskHistory(); }
  else setNotice("请在右上角输入管理员令牌并点击“保存令牌”。");
})();
