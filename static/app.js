/* 行迹 · 前端交互
   原生 fetch 读取 SSE 事件，内置一个够用的 Markdown 渲染器。 */

(() => {
  "use strict";

  const TOOL_LABELS = {
    get_date_info: "核对日期",
    get_weather: "查询天气",
    search_places_and_distance: "查询景点",
    calculate_budget: "核算预算",
    search_travel_tips: "检索攻略",
  };

  const SAFETY_LABELS = {
    prompt_injection: "提示词注入",
    unsafe_request: "危险请求",
    out_of_scope: "超出范围",
    empty_input: "空输入",
    tool_fallback: "工具降级",
    leakage_guard: "输出过滤",
    disclaimer: "边界说明",
  };

  const SAFETY_ACTIONS = {
    blocked: "已拦截",
    annotated: "已标注",
    warned: "已提醒",
  };

  const STATUS_LABELS = {
    success: "完成",
    fallback: "降级",
    error: "失败",
  };

  const CITY_GUIDES = [
    { city: "青岛", days: "5天4夜", desc: "海湾、老城与啤酒", q: "帮我规划青岛5天4夜旅游行程，预算3000元，喜欢海边、海鲜和啤酒文化。" },
    { city: "北京", days: "7天6夜", desc: "故宫、长城与胡同", q: "帮我规划北京7天6夜旅游行程，预算5000元，想去故宫、长城和胡同。" },
    { city: "成都", days: "3天2夜", desc: "大熊猫与慢生活", q: "帮我规划成都3天2夜旅游行程，预算2000元，喜欢大熊猫和地道美食。" },
    { city: "西安", days: "4天3夜", desc: "兵马俑与古城墙", q: "帮我规划西安4天3夜旅游行程，预算2500元，想去兵马俑和陕西历史博物馆。" },
    { city: "三亚", days: "5天4夜", desc: "海岛与热带雨林", q: "帮我规划三亚5天4夜旅游行程，预算6000元，喜欢海岛和度假。" },
    { city: "厦门", days: "4天3夜", desc: "鼓浪屿与环岛路", q: "帮我规划厦门4天3夜旅游行程，预算2500元，喜欢鼓浪屿和海边。" },
    { city: "重庆", days: "3天2夜", desc: "火锅、轻轨与夜景", q: "帮我规划重庆3天2夜旅游行程，预算1800元，喜欢火锅和夜景。" },
    { city: "杭州", days: "3天2夜", desc: "西湖与人文", q: "帮我规划杭州3天2夜旅游行程，预算2000元，喜欢西湖和人文景观。" },
    { city: "大理", days: "4天3夜", desc: "洱海、古城与苍山", q: "帮我规划大理4天3夜旅游行程，预算2800元，喜欢洱海和慢节奏旅行。" },
    { city: "广州", days: "3天2夜", desc: "早茶与岭南街巷", q: "帮我规划广州3天2夜旅游行程，预算2200元，想体验早茶和岭南文化。" },
  ];

  const state = {
    sessionId: createSessionId(),
    promptVersion: "v3",
    streaming: false,
  };

  const planningPending = new WeakMap();
  const $ = (selector) => document.querySelector(selector);

  const welcomeEl = $("#welcome");
  const messagesEl = $("#messages");
  const conversationEl = $("#conversation");
  const inputEl = $("#input");
  const composerEl = $("#composer");
  const sendBtn = $("#send-btn");
  const promptSelect = $("#prompt-select");
  const providerSelect = $("#provider-select");
  const keyInput = $("#llm-key-input");
  const llmApplyBtn = $("#llm-apply-btn");
  const clearBtn = $("#clear-btn");
  const themeToggle = $("#theme-toggle");
  const destinationList = $("#destination-list");
  const sidebar = $("#sidebar");
  const scrim = $("#scrim");
  const sidebarOpenBtn = $("#sidebar-open");
  const sidebarCloseBtn = $("#sidebar-close");
  const toastEl = $("#toast");

  let toastTimer = 0;

  function createSessionId() {
    const random = window.crypto && window.crypto.randomUUID
      ? window.crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    return `s_${random}`;
  }

  function toast(message) {
    toastEl.textContent = message;
    toastEl.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toastEl.classList.remove("is-visible"), 3200);
  }

  function scrollToBottom() {
    conversationEl.scrollTop = conversationEl.scrollHeight;
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDuration(milliseconds) {
    const value = Number(milliseconds) || 0;
    return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${value} ms`;
  }

  // ---------------------------------------------------------------------------
  // Markdown
  // ---------------------------------------------------------------------------

  function inlineMd(text) {
    let html = escapeHtml(text);
    const codeSpans = [];
    html = html.replace(/`([^`]+)`/g, (_, code) => {
      codeSpans.push(`<code>${code}</code>`);
      return `\u0000C${codeSpans.length - 1}\u0000`;
    });
    html = html.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, url) => {
      const safeUrl = /^(https?:\/\/|mailto:|#|\/)/i.test(url) ? url : "#";
      return `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/~~([^~]+)~~/g, "<del>$1</del>");
    return html.replace(/\u0000C(\d+)\u0000/g, (_, index) => codeSpans[Number(index)]);
  }

  function renderTable(lines) {
    const parseRow = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
    const header = parseRow(lines[0]);
    const rows = lines.slice(2).map(parseRow);
    let html = '<div class="table-wrap"><table><thead><tr>';
    header.forEach((cell) => {
      html += `<th>${inlineMd(cell)}</th>`;
    });
    html += "</tr></thead><tbody>";
    rows.forEach((row) => {
      html += "<tr>";
      row.forEach((cell) => {
        html += `<td>${inlineMd(cell)}</td>`;
      });
      html += "</tr>";
    });
    return `${html}</tbody></table></div>`;
  }

  function renderMarkdown(markdown) {
    const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
    let html = "";
    let index = 0;
    let listTag = null;
    let inQuote = false;

    const closeList = () => {
      if (listTag) {
        html += `</${listTag}>`;
        listTag = null;
      }
    };
    const closeQuote = () => {
      if (inQuote) {
        html += "</blockquote>";
        inQuote = false;
      }
    };

    while (index < lines.length) {
      const line = lines[index];
      const trimmed = line.trim();

      if (/^```/.test(trimmed)) {
        closeList();
        closeQuote();
        index += 1;
        const buffer = [];
        while (index < lines.length && !/^```/.test(lines[index].trim())) {
          buffer.push(lines[index]);
          index += 1;
        }
        index += 1;
        html += `<pre><code>${escapeHtml(buffer.join("\n"))}</code></pre>`;
        continue;
      }

      if (!trimmed) {
        closeList();
        closeQuote();
        index += 1;
        continue;
      }

      if (/^\|.*\|$/.test(trimmed) && index + 1 < lines.length && /^\|[\s:|-]+\|$/.test(lines[index + 1].trim())) {
        closeList();
        closeQuote();
        const tableLines = [];
        while (index < lines.length && /^\|.*\|$/.test(lines[index].trim())) {
          tableLines.push(lines[index]);
          index += 1;
        }
        html += renderTable(tableLines);
        continue;
      }

      if (/^\s*>\s?/.test(line)) {
        closeList();
        if (!inQuote) {
          html += "<blockquote>";
          inQuote = true;
        }
        html += `<p>${inlineMd(line.replace(/^\s*>\s?/, ""))}</p>`;
        index += 1;
        continue;
      }
      closeQuote();

      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        closeList();
        const level = heading[1].length;
        html += `<h${level}>${inlineMd(heading[2])}</h${level}>`;
        index += 1;
        continue;
      }

      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        closeList();
        html += "<hr>";
        index += 1;
        continue;
      }

      const unordered = line.match(/^\s*[-*+]\s+(.*)$/);
      if (unordered) {
        if (listTag !== "ul") {
          closeList();
          html += "<ul>";
          listTag = "ul";
        }
        html += `<li>${inlineMd(unordered[1])}</li>`;
        index += 1;
        continue;
      }

      const ordered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ordered) {
        if (listTag !== "ol") {
          closeList();
          html += "<ol>";
          listTag = "ol";
        }
        html += `<li>${inlineMd(ordered[1])}</li>`;
        index += 1;
        continue;
      }

      closeList();
      html += `<p>${inlineMd(line)}</p>`;
      index += 1;
    }

    closeList();
    closeQuote();
    return html;
  }

  // ---------------------------------------------------------------------------
  // 消息与过程
  // ---------------------------------------------------------------------------

  function hideWelcome() {
    welcomeEl.hidden = true;
  }

  function showWelcome() {
    welcomeEl.hidden = false;
    messagesEl.replaceChildren();
    conversationEl.scrollTop = 0;
  }

  function addUserMessage(text) {
    const message = document.createElement("div");
    message.className = "message user";
    const body = document.createElement("div");
    body.className = "user-text";
    body.textContent = text;
    message.appendChild(body);
    messagesEl.appendChild(message);
    scrollToBottom();
  }

  function appendPlanning() {
    const wrap = document.createElement("div");
    wrap.className = "planning";
    wrap.innerHTML =
      '<div class="planning-title"><span class="spinner"></span><span class="planning-title-text">正在准备</span></div>' +
      '<ol class="planning-steps"></ol>';
    planningPending.set(wrap, []);
    messagesEl.appendChild(wrap);
    scrollToBottom();
    return wrap;
  }

  function setPlanningTitle(wrap, text) {
    const title = wrap.querySelector(".planning-title-text");
    if (title) title.textContent = text;
  }

  function addPlanningStep(wrap, toolName, label) {
    const list = wrap.querySelector(".planning-steps");
    const item = document.createElement("li");
    item.className = "planning-step";
    item.innerHTML = `<span class="tool-label">${escapeHtml(label)}</span> · 正在处理`;
    list.appendChild(item);
    planningPending.get(wrap).push({ name: toolName, el: item });
    scrollToBottom();
  }

  function finishPlanningStep(wrap, toolName, label, status, latency, summary) {
    const pending = planningPending.get(wrap);
    const position = pending.findIndex((entry) => entry.name === toolName);
    let item = null;

    if (position >= 0) {
      item = pending.splice(position, 1)[0].el;
    } else {
      const list = wrap.querySelector(".planning-steps");
      item = document.createElement("li");
      list.appendChild(item);
    }

    item.className = "planning-step is-done";
    const statusLabel = STATUS_LABELS[status] || "完成";
    item.innerHTML = `<span class="tool-label">${escapeHtml(label)}</span> · ${escapeHtml(statusLabel)} · ${escapeHtml(formatDuration(latency))}`;
    if (summary) item.title = summary;
  }

  function handleStepEvent(wrap, event) {
    switch (event.type) {
      case "llm_thinking":
        setPlanningTitle(wrap, `正在分析需求 · 第 ${event.step || 1} 步`);
        break;
      case "tool_start": {
        const label = TOOL_LABELS[event.tool_name] || "工具调用";
        addPlanningStep(wrap, event.tool_name, label);
        setPlanningTitle(wrap, `正在${label}`);
        break;
      }
      case "tool_end": {
        const label = TOOL_LABELS[event.tool_name] || "工具调用";
        finishPlanningStep(wrap, event.tool_name, label, event.status, event.latency_ms, event.summary);
        break;
      }
      case "llm_force_finalize":
        setPlanningTitle(wrap, "正在整理最终方案");
        break;
      case "done":
        setPlanningTitle(wrap, "已生成回复");
        break;
      default:
        break;
    }
  }

  function buildSafetyHtml(events) {
    if (!Array.isArray(events) || !events.length) return "";
    return `<div class="answer-foot">${events.map((event) => {
      const action = SAFETY_ACTIONS[event.action] || event.action || "提示";
      const label = SAFETY_LABELS[event.event_type] || event.event_type || "安全事件";
      const reason = event.reason ? ` title="${escapeHtml(event.reason)}"` : "";
      return `<span class="caution ${escapeHtml(event.action || "")}"${reason}>${escapeHtml(action)} · ${escapeHtml(label)}</span>`;
    }).join("")}</div>`;
  }

  function buildTraceHtml(toolCalls, metadata) {
    if (!toolCalls.length) return "";

    const traceItems = toolCalls.map((tool) => {
      const status = ["success", "fallback", "error"].includes(tool.status) ? tool.status : "error";
      const statusLabel = STATUS_LABELS[status];
      const label = TOOL_LABELS[tool.tool_name] || "工具调用";
      const hasArguments = tool.arguments && typeof tool.arguments === "object" && Object.keys(tool.arguments).length;
      const argumentsHtml = hasArguments
        ? `<details class="trace-args"><summary>调用参数</summary><pre>${escapeHtml(JSON.stringify(tool.arguments, null, 2))}</pre></details>`
        : "";
      const sourceHtml = tool.source ? `<p class="trace-source">来源：${escapeHtml(tool.source)}</p>` : "";
      const summaryHtml = tool.result_summary ? `<p class="trace-summary">${escapeHtml(tool.result_summary)}</p>` : "";

      return `<div class="trace-item">
        <div class="trace-item-head">
          <span class="trace-status ${escapeHtml(status)}" title="${escapeHtml(statusLabel)}"></span>
          <span class="trace-tool-label">${escapeHtml(label)}</span>
          <span class="trace-tool-name">${escapeHtml(tool.tool_name || "")}</span>
          <span class="trace-latency">${escapeHtml(formatDuration(tool.latency_ms))}</span>
        </div>
        ${summaryHtml}
        ${sourceHtml}
        ${argumentsHtml}
      </div>`;
    }).join("");

    const steps = Number(metadata.total_steps) || 0;
    const latency = formatDuration(metadata.latency_ms);
    return `<details class="trace">
      <summary>
        <span class="trace-summary-main">工具与依据</span>
        <span class="trace-summary-meta">${toolCalls.length} 次调用 · ${steps} 步 · ${escapeHtml(latency)}</span>
      </summary>
      <div class="trace-body">
        ${traceItems}
        <div class="trace-meta">模型 ${escapeHtml(metadata.model || "—")} · Prompt ${escapeHtml(metadata.prompt_version || "—")} · Tokens ${Number(metadata.total_tokens) || 0}</div>
      </div>
    </details>`;
  }

  function addAssistantResult(data) {
    const message = document.createElement("div");
    message.className = "message assistant";

    const metadata = data.metadata && typeof data.metadata === "object" ? data.metadata : {};
    const toolCalls = Array.isArray(data.tool_calls) ? data.tool_calls : [];
    const answer = document.createElement("article");
    answer.className = `answer${data.blocked ? " is-blocked" : ""}`;
    answer.innerHTML =
      `<div class="answer-head"><svg class="brand-mark" aria-hidden="true"><use href="#icon-compass"></use></svg><strong>行迹</strong></div>` +
      `<div class="answer-body">${renderMarkdown(data.reply || "")}</div>` +
      buildSafetyHtml(data.safety_events) +
      buildTraceHtml(toolCalls, metadata);

    message.appendChild(answer);
    messagesEl.appendChild(message);
    scrollToBottom();
  }

  function addNotice(title, detail, isConfig = false) {
    const message = document.createElement("div");
    message.className = "message assistant";
    const answer = document.createElement("article");
    answer.className = `answer notice${isConfig ? " is-config" : ""}`;
    answer.innerHTML =
      `<p class="notice-title">${escapeHtml(title)}</p>` +
      `<p>${escapeHtml(detail || "请求没有完成，请稍后再试。")}</p>`;
    message.appendChild(answer);
    messagesEl.appendChild(message);
    scrollToBottom();
  }

  // ---------------------------------------------------------------------------
  // SSE 与发送
  // ---------------------------------------------------------------------------

  async function readEventStream(response, onEvent) {
    if (!response.body) {
      throw new Error("当前浏览器不支持流式响应");
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        const rawEvent = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        rawEvent.split("\n").forEach((line) => {
          if (!line.startsWith("data:")) return;
          const payload = line.slice(5).trim();
          if (!payload) return;
          try {
            onEvent(JSON.parse(payload));
          } catch (error) {
            // 单帧解析失败不影响后续事件。
          }
        });
        boundary = buffer.indexOf("\n\n");
      }
    }
  }

  async function sendMessage(rawText) {
    if (state.streaming) {
      toast("当前回复还在生成，请稍等");
      return;
    }

    const message = String(rawText || "").trim();
    if (!message) return;

    state.streaming = true;
    sendBtn.disabled = true;
    welcomeEl.hidden = true;
    addUserMessage(message);
    const planning = appendPlanning();

    let result = null;
    let errorMessage = "";
    let isConfigError = false;

    try {
      const response = await fetch("/api/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, session_id: state.sessionId }),
      });

      if (!response.ok) {
        let detail = "";
        try {
          const payload = await response.json();
          detail = payload.error || payload.config_error || payload.message || "";
        } catch (error) {
          // 响应体不是 JSON 时只显示状态码。
        }
        throw new Error(detail || `请求失败（HTTP ${response.status}）`);
      }

      await readEventStream(response, (event) => {
        if (event.type === "result") {
          result = event.data;
        } else if (event.type === "config_error") {
          isConfigError = true;
          errorMessage = event.message || "";
        } else if (event.type === "error") {
          errorMessage = event.message || "请求没有完成";
        } else {
          handleStepEvent(planning, event);
        }
      });
    } catch (error) {
      errorMessage = error && error.message ? error.message : String(error);
    } finally {
      planning.remove();
      state.streaming = false;
      sendBtn.disabled = false;
    }

    if (result) {
      addAssistantResult(result);
    } else if (errorMessage) {
      addNotice(isConfigError ? "模型尚未配置" : "请求未完成", errorMessage, isConfigError);
    } else {
      addNotice("请求未完成", "没有收到有效回复，请重试。");
    }

    if (window.matchMedia("(pointer: fine)").matches) {
      inputEl.focus({ preventScroll: true });
    }
  }

  // ---------------------------------------------------------------------------
  // 配置、目的地与状态
  // ---------------------------------------------------------------------------

  function promptLabel(version) {
    return ({
      v1: "V1 · 基础",
      v2: "V2 · 结构化",
      v2_5_failed: "V2.5 · 失败留痕",
      v3: "V3 · 正式版",
    })[version] || version;
  }

  function renderDestinations() {
    destinationList.innerHTML = CITY_GUIDES.map((guide, index) => `
      <button class="destination-item" type="button" data-q="${escapeHtml(guide.q)}" title="规划${escapeHtml(guide.city)}行程">
        <span class="destination-index">${String(index + 1).padStart(2, "0")}</span>
        <span class="destination-copy">
          <span class="destination-name">${escapeHtml(guide.city)}</span>
          <span class="destination-desc">${escapeHtml(guide.desc)}</span>
        </span>
        <span class="destination-days">${escapeHtml(guide.days)}</span>
      </button>`).join("");
  }

  function renderSettings(config) {
    const toolCount = $("#tool-count");
    const toolList = $("#tool-list");
    const tools = config && Array.isArray(config.tools) ? config.tools : [];
    toolCount.textContent = String(tools.length);
    toolList.innerHTML = tools.map((tool) => {
      const label = TOOL_LABELS[tool] || "扩展工具";
      return `<li><span>${escapeHtml(label)}</span><code>${escapeHtml(tool)}</code></li>`;
    }).join("");

    const providers = config && Array.isArray(config.providers) && config.providers.length
      ? config.providers
      : [{ id: "deepseek", label: "DeepSeek" }];
    providerSelect.replaceChildren(...providers.map((provider) => {
      const option = document.createElement("option");
      option.value = provider.id;
      option.textContent = provider.label;
      if (provider.model) option.title = `${provider.label} · ${provider.model}`;
      return option;
    }));
    const current = (config && config.current_provider) || providers[0].id;
    providerSelect.value = providers.some((provider) => provider.id === current) ? current : providers[0].id;
  }

  async function loadConfig() {
    let config = null;
    try {
      const response = await fetch("/api/config");
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      config = await response.json();
    } catch (error) {
      config = null;
    }

    const versions = config && Array.isArray(config.prompt_versions) && config.prompt_versions.length
      ? config.prompt_versions
      : ["v3"];
    promptSelect.replaceChildren(...versions.map((version) => {
      const option = document.createElement("option");
      option.value = version;
      option.textContent = promptLabel(version);
      return option;
    }));
    const current = (config && config.current_prompt) || "v3";
    promptSelect.value = versions.includes(current) ? current : versions[versions.length - 1];
    state.promptVersion = promptSelect.value;

    renderSettings(config);
  }

  async function applyProvider() {
    if (state.streaming) {
      toast("当前回复还在生成，稍后再切换");
      return;
    }

    const provider = providerSelect.value;
    const apiKey = keyInput.value.trim();
    const selected = providerSelect.options[providerSelect.selectedIndex];
    const label = selected ? selected.textContent : provider;
    llmApplyBtn.disabled = true;

    try {
      const response = await fetch("/api/llm_config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, api_key: apiKey }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) {
        throw new Error(payload.error || "切换失败");
      }
      keyInput.value = "";
      toast(`已切换到 ${label}`);
    } catch (error) {
      toast(error && error.message ? error.message : "切换失败");
    } finally {
      llmApplyBtn.disabled = false;
    }
  }

  // ---------------------------------------------------------------------------
  // 侧栏、主题与清空
  // ---------------------------------------------------------------------------

  function setSidebar(open) {
    document.body.classList.toggle("sidebar-open", open);
    sidebarOpenBtn.setAttribute("aria-expanded", String(open));
    if (open) {
      sidebarCloseBtn.focus({ preventScroll: true });
    }
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    themeToggle.setAttribute("aria-label", theme === "dark" ? "切换到浅色主题" : "切换到深色主题");
  }

  function resetConversationUI() {
    messagesEl.replaceChildren();
    welcomeEl.hidden = false;
    conversationEl.scrollTop = 0;
    state.sessionId = createSessionId();
  }

  // ---------------------------------------------------------------------------
  // 事件绑定
  // ---------------------------------------------------------------------------

  destinationList.addEventListener("click", (event) => {
    const button = event.target.closest(".destination-item");
    if (!button) return;
    setSidebar(false);
    sendMessage(button.dataset.q);
  });

  document.querySelectorAll(".starter").forEach((button) => {
    button.addEventListener("click", () => sendMessage(button.dataset.q));
  });

  composerEl.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = inputEl.value;
    if (state.streaming) {
      toast("当前回复还在生成，请稍等");
      return;
    }
    inputEl.value = "";
    autoResize();
    sendMessage(text);
  });

  function autoResize() {
    inputEl.style.height = "auto";
    inputEl.style.height = `${Math.min(inputEl.scrollHeight, 160)}px`;
  }

  inputEl.addEventListener("input", autoResize);
  inputEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      composerEl.requestSubmit();
    }
  });

  providerSelect.addEventListener("change", () => {
    keyInput.value = "";
    keyInput.focus({ preventScroll: true });
  });
  llmApplyBtn.addEventListener("click", applyProvider);
  keyInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      applyProvider();
    }
  });

  promptSelect.addEventListener("change", async () => {
    const next = promptSelect.value;
    const previous = state.promptVersion;
    if (next === previous) return;
    if (state.streaming) {
      promptSelect.value = previous;
      toast("当前回复还在生成，稍后再切换");
      return;
    }

    promptSelect.disabled = true;
    try {
      const response = await fetch("/api/set_prompt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt_version: next }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) throw new Error(payload.error || "切换失败");
      state.promptVersion = next;
      resetConversationUI();
      toast(`已切换到 ${promptLabel(next)}`);
    } catch (error) {
      promptSelect.value = previous;
      toast(error && error.message ? error.message : "切换失败");
    } finally {
      promptSelect.disabled = false;
    }
  });

  clearBtn.addEventListener("click", async () => {
    if (state.streaming) {
      toast("当前回复还在生成，稍后再清空");
      return;
    }
    try {
      await fetch("/api/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: state.sessionId }),
      });
    } catch (error) {
      toast("清空请求失败，已启动新的本地会话");
    }
    resetConversationUI();
    inputEl.focus({ preventScroll: true });
  });

  themeToggle.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next);
    try {
      localStorage.setItem("xingji-theme", next);
    } catch (error) {
      // 隐私模式下无法写入 localStorage 时忽略。
    }
  });

  sidebarOpenBtn.addEventListener("click", () => setSidebar(true));
  sidebarCloseBtn.addEventListener("click", () => setSidebar(false));
  scrim.addEventListener("click", () => setSidebar(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setSidebar(false);
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 980) setSidebar(false);
  });

  // ---------------------------------------------------------------------------
  // 初始化
  // ---------------------------------------------------------------------------

  let theme = "light";
  try {
    theme = localStorage.getItem("xingji-theme") || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  } catch (error) {
    theme = "light";
  }
  applyTheme(theme);

  renderDestinations();
  loadConfig();
})();
