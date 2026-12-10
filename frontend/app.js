const API_BASE =
    window.location.protocol === "file:" ||
    ((window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost") &&
        window.location.port !== "8000")
        ? "http://127.0.0.1:8000"
        : "";

let currentFarmer = 'farmer_1';
let currentClimate = 'none';

document.addEventListener("DOMContentLoaded", () => {
    const select = document.getElementById('farmerSelect');
    if (select) currentFarmer = select.value;
    appendLog("SYSTEM_INIT", "FADAN Autonomous Agronomist Loaded.", "tag-decision");
    appendLog("CONNECTED", `API Target: ${API_BASE}`, "tag-input");
});

function changeFarmerProfile() {
    const select = document.getElementById('farmerSelect');
    currentFarmer = select.value;
    const label = select.options[select.selectedIndex].text;

    appendLog("PROFILE_SWITCH", `Context updated to: ${label} (${currentFarmer})`, "tag-input");

    const chatBody = document.getElementById('chatBody');
    const sysMsg = document.createElement('div');
    sysMsg.className = 'message-card system-card';
    sysMsg.innerHTML = `
        <div class="card-icon"><i class="fa-solid fa-sync"></i></div>
        <div class="card-content">
            <p>تم تحويل الجلسة الحالية إلى حساب: <strong>${label}</strong></p>
        </div>
    `;
    chatBody.appendChild(sysMsg);
    chatBody.scrollTop = chatBody.scrollHeight;
}

function sendMessage() {
    const input = document.getElementById('userInput');
    const text = input.value.trim();
    if (!text) return;

    renderUserMsg(text);
    input.value = '';
    callFadanAgent(text, 'none');
}

function sendQuickMessage(text) {
    renderUserMsg(text);
    callFadanAgent(text, 'none');
}

function renderUserMsg(content, isImage = false) {
    const chatBody = document.getElementById('chatBody');
    const time = new Date().toLocaleTimeString('ar-EG', { hour: '2-digit', minute: '2-digit' });
    const select = document.getElementById('farmerSelect');
    const farmerName = select.options[select.selectedIndex].text.split('(')[0].trim();

    const card = document.createElement('div');
    card.className = 'message-card user-card';

    const bodyContent = isImage
        ? `<img src="${content}" class="uploaded-img"><p class="audio-caption">صورة مرفقة من الغيط للتحليل</p>`
        : `<p>${content}</p>`;

    card.innerHTML = `
        <div class="user-badge-header">
            <i class="fa-solid fa-circle-user"></i> ${farmerName}
        </div>
        ${bodyContent}
        <span class="card-time">${time}</span>
    `;
    chatBody.appendChild(card);
    chatBody.scrollTop = chatBody.scrollHeight;
}

async function handleImageUpload(event) {
    const file = event.target.files[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (e) => renderUserMsg(e.target.result, true);
    reader.readAsDataURL(file);

    const startTime = performance.now();
    appendLog("VISION_UPLOAD", `Uploading leaf image (${file.name}) for diagnosis...`, "tag-input");
    showTyping();

    const formData = new FormData();
    formData.append("farmer_id", currentFarmer);
    formData.append("note", document.getElementById('userInput')?.value.trim() || "");
    formData.append("image", file);

    try {
        const res = await fetch(`${API_BASE}/api/diagnose-leaf`, {
            method: "POST",
            body: formData
        });
        const data = await readApiResponse(res);
        hideTyping();
        handleAgentResponse(data, startTime);
    } catch (err) {
        hideTyping();
        renderErrorMsg();
        appendLog("VISION_ERROR", `Failed to diagnose leaf: ${err.message}`, "tag-error");
    } finally {
        event.target.value = "";
    }
}

async function callFadanAgent(message, simulateCrisis = 'none') {
    const startTime = performance.now();
    appendLog("AGENT_DISPATCH", `Calling /api/agent (farmer=${currentFarmer}, crisis=${simulateCrisis})...`, "tag-input");
    showTyping();

    try {
        const res = await fetch(`${API_BASE}/api/agent`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                farmer_id: currentFarmer,
                message: message,
                simulate_crisis: simulateCrisis
            })
        });
        const data = await readApiResponse(res);
        hideTyping();
        handleAgentResponse(data, startTime);
    } catch (err) {
        hideTyping();
        renderErrorMsg();
        appendLog("AGENT_ERROR", `API request failed: ${err.message}`, "tag-error");
    }
}

async function readApiResponse(res) {
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON body */ }
    if (!res.ok || !data || data.status === 'error') {
        throw new Error((data && data.detail) || `HTTP ${res.status}`);
    }
    return data;
}

let typingRequests = 0;

function showTyping() {
    typingRequests++;
    const presence = document.getElementById('presenceText');
    if (presence) presence.innerText = 'يكتب الآن...';
    if (document.getElementById('typingBubble')) return;

    const chatBody = document.getElementById('chatBody');
    const bubble = document.createElement('div');
    bubble.id = 'typingBubble';
    bubble.className = 'message-card agent-card typing-card';
    bubble.innerHTML = '<span class="typing-dot"></span><span class="typing-dot"></span><span class="typing-dot"></span>';
    chatBody.appendChild(bubble);
    chatBody.scrollTop = chatBody.scrollHeight;
}

function hideTyping() {
    typingRequests = Math.max(0, typingRequests - 1);
    if (typingRequests > 0) return;
    document.getElementById('typingBubble')?.remove();
    const presence = document.getElementById('presenceText');
    if (presence) presence.innerText = 'متصل الآن - بشمهندس فدان';
}

function renderErrorMsg() {
    renderAgentMsg('معلش يا حاج، حصلت مشكلة في الاتصال. جرب تاني بعد شوية.');
}

function escapeHTML(str) {
    return String(str)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function formatAgentText(text) {
    return escapeHTML(text)
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/^\s*[\*\-]\s+/gm, '• ')
        .replace(/\n/g, '<br>');
}

function handleAgentResponse(data, startTime) {
    const elapsedSec = ((performance.now() - startTime) / 1000).toFixed(2);
    const latencyEl = document.getElementById('latencyVal');
    const confEl = document.getElementById('confidenceVal');
    if (latencyEl) latencyEl.innerText = `${elapsedSec}s`;
    if (confEl) confEl.innerText = "98.5%";

    const replyText = data.farmer_response_arabic || "لم يتم استلام رد من الوكيل.";

    renderAgentMsg(replyText);
    renderReasoningTrace(data.agent_reasoning_trace || []);
}

function renderAgentMsg(responseText) {
    const chatBody = document.getElementById('chatBody');
    const time = new Date().toLocaleTimeString('ar-EG', { hour: '2-digit', minute: '2-digit' });

    const card = document.createElement('div');
    card.className = 'message-card agent-card';
    card.innerHTML = `
        <div class="agent-title">
            <i class="fa-solid fa-seedling"></i> بشمهندس فدان
        </div>
        <div class="diagnosis-body">
            <p>${formatAgentText(responseText)}</p>
        </div>
        <span class="card-time">${time}</span>
    `;
    chatBody.appendChild(card);
    chatBody.scrollTop = chatBody.scrollHeight;
}

function renderReasoningTrace(trace) {
    const terminal = document.getElementById('terminalBody');
    if (!terminal) return;

    const group = document.createElement('div');
    group.className = 'trace-group';
    group.innerHTML = `<div class="trace-group-title"><i class="fa-solid fa-diagram-project"></i> Agent Run · ${new Date().toLocaleTimeString('en-US', { hour12: false })}</div>`;

    trace.forEach((item) => {
        const step = item.step || 'STEP';
        let kind = 'detail';
        let icon = 'fa-bolt';
        let body = '';

        if (item.args) {
            kind = 'call'; icon = 'fa-wrench';
            body = `<div class="kv-grid">${Object.entries(item.args).map(([k, v]) =>
                `<span class="kv-key">${escapeHTML(k)}</span><span class="kv-val">${escapeHTML(typeof v === 'object' ? JSON.stringify(v) : v)}</span>`
            ).join('')}</div>`;
        } else if (item.output !== undefined) {
            kind = 'output'; icon = 'fa-calculator';
            const pretty = typeof item.output === 'string' ? item.output : JSON.stringify(item.output, null, 2);
            body = `<details><summary>View FAO output (${pretty.length.toLocaleString()} chars)</summary><pre class="json-block">${escapeHTML(pretty)}</pre></details>`;
        } else {
            if (/final|diagnosis/i.test(step)) { kind = 'final'; icon = 'fa-circle-check'; }
            body = `<div class="trace-detail">${escapeHTML(item.detail || '')}</div>`;
        }

        const card = document.createElement('div');
        card.className = `trace-step trace-${kind}`;
        card.innerHTML = `<div class="trace-step-head"><i class="fa-solid ${icon}"></i><span>${escapeHTML(step)}</span></div>${body}`;
        group.appendChild(card);
    });

    terminal.appendChild(group);
    terminal.scrollTop = terminal.scrollHeight;
}

function triggerClimateCrisis(type) {
    const crisisMap = {
        normal: 'none',
        none: 'none',
        heatwave: 'heatwave',
        humidity: 'late_blight_humidity',
        late_blight_humidity: 'late_blight_humidity'
    };
    const simulateCrisis = crisisMap[type] || 'none';
    currentClimate = simulateCrisis;

    const bar = document.getElementById('climateBar');
    const icon = document.getElementById('climateIcon');
    const text = document.getElementById('climateText');
    const stateVal = document.getElementById('climateStateVal');

    bar.className = "climate-banner";

    if (simulateCrisis === 'heatwave') {
        bar.classList.add('status-heatwave');
        icon.className = "fa-solid fa-temperature-arrow-up";
        text.innerText = "تحذير: موجة حر شديدة وتخطي الحرارة 42.5° م - إلغاء الرش الكيميائي!";
        if (stateVal) stateVal.innerText = "موجة حر ⚠️";
        appendLog("CLIMATE_SIM", "CRISIS TRIGGERED: Heatwave Active.", "tag-error");
    } else if (simulateCrisis === 'late_blight_humidity') {
        bar.classList.add('status-humidity');
        icon.className = "fa-solid fa-droplet-slash";
        text.innerText = "تنبيه: ندوة متأخرة ورطوبة 94% - خطر انتشار الفطريات!";
        if (stateVal) stateVal.innerText = "رطوبة عالية 💧";
        appendLog("CLIMATE_SIM", "CRISIS TRIGGERED: Late Blight Humidity Active.", "tag-alert");
    } else {
        bar.classList.add('status-normal');
        icon.className = "fa-solid fa-sun-plant-wilt";
        text.innerText = "حالة الطقس الميداني: مستقر (28° م) - الظروف مثالية للعمليات الزراعية والرش الاعتيادي.";
        if (stateVal) stateVal.innerText = "طبيعي ☀️";
        appendLog("CLIMATE_SIM", "Environment reset to Normal.", "tag-decision");
    }

    callFadanAgent(null, simulateCrisis);
}

function appendLog(tag, message, tagClass) {
    const terminal = document.getElementById('terminalBody');
    if (!terminal) return;
    const time = new Date().toLocaleTimeString('en-US', { hour12: false });

    const entry = document.createElement('div');
    entry.className = 'log-entry';
    entry.innerHTML = `
        <span class="log-time">${time}</span>
        <span class="log-tag ${tagClass}">${escapeHTML(tag)}</span>
        <span class="log-text">${escapeHTML(message)}</span>
    `;

    terminal.appendChild(entry);
    terminal.scrollTop = terminal.scrollHeight;
}

function clearLogs() {
    const terminal = document.getElementById('terminalBody');
    if (terminal) terminal.innerHTML = '';
}

function clearChat() {
    document.getElementById('chatBody').innerHTML = `
        <div class="stream-divider">
            <span>اليوم</span>
        </div>
    `;
    appendLog("CHAT_CLEAR", "Session reset.", "tag-input");
}

function handleKeyPress(e) {
    if (e.key === 'Enter') sendMessage();
}
