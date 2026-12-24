function safeLoadJSON(key, fallback) {
    try {
        const raw = localStorage.getItem(key);
        return raw ? JSON.parse(raw) : fallback;
    } catch {
        return fallback;
    }
}

let transactions = [];
let budget = 0;
let savingsGoal = { name: "", target: 0 };
let authSession = null;

let calcHistory = safeLoadJSON("calcHistory", []);
if (!Array.isArray(calcHistory)) calcHistory = [];

let editingId = null;
let idCounter = 0;
let toastTimer = null;
let highlightedIds = new Set();
let isSendingAssistant = false;

const CHART_COLORS = [
    "#4338ca", "#10b981", "#f59e0b", "#e11d48",
    "#7c3aed", "#06b6d4", "#ec4899", "#64748b"
];

const CATEGORY_ICONS = {
    Food: "ðŸ½ï¸",
    Travel: "ðŸš—",
    Shopping: "ðŸ›ï¸",
    Education: "ðŸ“š",
    Medical: "ðŸ’Š",
    Bills: "ðŸ§¾",
    Salary: "ðŸ’¼",
    Business: "ðŸ“ˆ",
    Other: "ðŸ“Œ"
};

const $ = id => document.getElementById(id);

function nextId() {
    idCounter = (idCounter + 1) % 1000;
    return Date.now() * 1000 + idCounter;
}

function todayLocal() {
    const now = new Date();
    const year = now.getFullYear();
    const month = String(now.getMonth() + 1).padStart(2, "0");
    const day = String(now.getDate()).padStart(2, "0");
    return `${year}-${month}-${day}`;
}

function dateOffsetLocal(daysBack) {
    const d = new Date();
    d.setDate(d.getDate() - daysBack);
    const year = d.getFullYear();
    const month = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${year}-${month}-${day}`;
}

function currentMonthLocal() {
    return todayLocal().slice(0, 7);
}

function isValidDateString(value) {
    return /^\d{4}-\d{2}-\d{2}$/.test(String(value || ""));
}

function categoryIcon(category) {
    return CATEGORY_ICONS[category] || "ðŸ·ï¸";
}

function showToast(text) {
    const toast = $("toast");
    if (!toast) return;
    toast.textContent = text;
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        toast.classList.remove("show");
    }, 2800);
}

function saveData() {
    updateDashboard();
    displayTransactions();
}

async function api(path, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    const response = await fetch(path, { ...options, headers });
    const data = response.status === 204 ? {} : await response.json();
    if (!response.ok) throw new Error(data.error || "Request failed.");
    return data;
}

function showDashboard(user) {
    $("authPanel").classList.add("hidden");
    $("dashboardRoot").classList.remove("hidden");
    $("dashboardHeader").classList.remove("hidden");
    $("accountEmail").textContent = user?.email || "Signed in";
}

function showAuth(message = "Sign in to open your private dashboard.") {
    $("authPanel").classList.remove("hidden");
    $("dashboardRoot").classList.add("hidden");
    $("dashboardHeader").classList.add("hidden");
    $("authMessage").textContent = message;
}

async function loadAccountData() {
    try {
        const data = await api("/api/data");
        transactions = data.transactions.map(t => ({ ...t, id: t.id, amount: Number(t.amount), date: t.transaction_date || t.date, note: t.description || t.note || "", mode: t.payment_mode || "Cash" }));
        budget = Number(data.budget || 0);
        savingsGoal = { name: data.goal.goal_name || "", target: Number(data.goal.target_amount || 0), current: Number(data.goal.current_amount || 0) };
        showDashboard(data.user);
        updateDashboard(); displayTransactions();
    } catch (err) {
        showAuth(err.message);
    }
}

async function saveTransaction(tx, id = null) {
    const path = id ? `/api/transactions/${encodeURIComponent(id)}` : "/api/transactions";
    return api(path, { method: id ? "PATCH" : "POST", body: JSON.stringify(tx) });
}

function money(amount) {
    return "â‚¹" + Number(amount).toLocaleString("en-IN", {
        maximumFractionDigits: 2
    });
}

function compactMoney(amount) {
    if (amount >= 100000) return "â‚¹" + (amount / 100000).toFixed(1) + "L";
    if (amount >= 1000) return "â‚¹" + (amount / 1000).toFixed(1) + "k";
    return "â‚¹" + Math.round(amount);
}

// Theme
function applyTheme(theme) {
    const normalized = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", normalized);
    localStorage.setItem("theme", normalized);
    $("themeToggleBtn").textContent = normalized === "dark" ? "â˜€ï¸" : "ðŸŒ™";
    $("themeToggleBtn").title =
        normalized === "dark" ? "Switch to Light Mode" : "Switch to Dark Mode";
}

$("themeToggleBtn").addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
});

// Category helpers
function getPresetCategories() {
    return Array.from($("category").options)
        .map(opt => opt.value)
        .filter(val => val !== "Other");
}

function toggleCustomCategory(focus = false) {
    const isOther = $("category").value === "Other";
    const customWrap = $("customCategoryWrap");
    const customInput = $("customCategory");
    customWrap.classList.toggle("hidden", !isOther);
    customInput.required = isOther;
    if (!isOther) {
        customInput.value = "";
    } else if (focus) {
        customInput.focus();
    }
}

function resetFormState() {
    $("transactionForm").reset();
    $("date").value = todayLocal();
    $("paymentMode").value = "Cash";
    editingId = null;
    $("submitBtn").textContent = "+ Add Transaction";
    $("cancelEditBtn").classList.add("hidden");
    toggleCustomCategory(false);
}

// Dashboard updates
function updateDashboard() {
    let income = 0;
    let expense = 0;
    let incomeCount = 0;

    const currentMonth = currentMonthLocal();
    let monthSpend = 0;

    transactions.forEach(t => {
        if (t.type === "income") {
            income += t.amount;
            incomeCount += 1;
        } else {
            expense += t.amount;
            if (String(t.date || "").startsWith(currentMonth)) {
                monthSpend += t.amount;
            }
        }
    });

    const balance = income - expense;
    const savingsRate = income > 0 ? Math.round((balance / income) * 100) : 0;

    $("income").textContent = money(income);
    $("expense").textContent = money(expense);
    $("balance").textContent = money(balance);
    $("savingsRatePill").textContent = `Savings: ${savingsRate}%`;
    $("txCountHero").textContent =
        `${transactions.length} ${transactions.length === 1 ? "entry" : "entries"}`;
    $("incomeSub").textContent =
        `${incomeCount} ${incomeCount === 1 ? "entry" : "entries"}`;
    $("expenseSub").textContent = `This month: ${money(monthSpend)}`;

    updateBudget(monthSpend);
    updateSavingsGoal(balance);
    updateDonutChart();
    updateWeeklyChart();
}

function updateBudget(monthSpent) {
    const currentMonth = currentMonthLocal();
    const spent = typeof monthSpent === "number"
        ? monthSpent
        : transactions
            .filter(t => t.type === "expense" && String(t.date || "").startsWith(currentMonth))
            .reduce((sum, t) => sum + t.amount, 0);

    $("budgetInput").value = budget || "";
    const progress = $("budgetProgress");

    if (!budget) {
        $("budgetText").textContent = "No budget set";
        $("budgetAlert").textContent = "";
        progress.style.width = "0%";
        progress.style.background = "var(--income)";
        $("budgetLeft").textContent = "Not set";
        $("budgetLeft").style.color = "var(--text)";
        $("budgetLeftSub").textContent = "Set target below";
        return;
    }

    const remaining = budget - spent;
    const percentage = (spent / budget) * 100;

    $("budgetText").textContent =
        `${money(spent)} spent of ${money(budget)} (${Math.round(percentage)}%)`;
    progress.style.width = Math.min(percentage, 100) + "%";

    $("budgetLeft").textContent = money(remaining);
    if (remaining < 0) {
        $("budgetLeft").style.color = "var(--expense)";
        $("budgetLeftSub").textContent = "Over monthly limit";
    } else {
        $("budgetLeft").style.color = "var(--income)";
        $("budgetLeftSub").textContent = `${Math.round(percentage)}% used`;
    }

    if (percentage >= 100) {
        progress.style.background = "var(--expense)";
        $("budgetAlert").textContent = "âš ï¸ Budget exceeded!";
        $("budgetAlert").style.color = "var(--expense)";
    } else if (percentage >= 80) {
        progress.style.background = "var(--warning)";
        $("budgetAlert").textContent = "âš ï¸ Used 80%+ of monthly budget.";
        $("budgetAlert").style.color = "var(--warning)";
    } else {
        progress.style.background = "var(--income)";
        $("budgetAlert").textContent = "âœ… Within your budget.";
        $("budgetAlert").style.color = "var(--income)";
    }
}

function updateSavingsGoal(currentBalance) {
    $("goalNameInput").value = savingsGoal.name || "";
    $("goalTargetInput").value = savingsGoal.target || "";

    const target = Number(savingsGoal.target || 0);
    const name = String(savingsGoal.name || "").trim();

    if (!target || target <= 0) {
        $("goalText").textContent = "No savings goal set yet.";
        $("goalProgress").style.width = "0%";
        $("goalStatus").textContent = "";
        return;
    }

    const saved = Math.max(0, currentBalance);
    const pct = Math.min((saved / target) * 100, 100);
    const label = name || "Savings Goal";

    $("goalText").textContent =
        `${label}: ${money(saved)} of ${money(target)} (${Math.round(pct)}%)`;
    $("goalProgress").style.width = pct + "%";

    if (saved >= target) {
        $("goalStatus").textContent = `ðŸŽ‰ Goal reached!`;
        $("goalStatus").style.color = "var(--income)";
    } else {
        $("goalStatus").textContent = `${money(target - saved)} more to go.`;
        $("goalStatus").style.color = "var(--primary)";
    }
}

function updateDonutChart() {
    const categories = {};
    let totalSpent = 0;

    transactions
        .filter(t => t.type === "expense")
        .forEach(t => {
            categories[t.category] = (categories[t.category] || 0) + t.amount;
            totalSpent += t.amount;
        });

    const sorted = Object.entries(categories).sort((a, b) => b[1] - a[1]);
    const svg = $("donutChart");
    const legend = $("donutLegend");

    svg.innerHTML = "";
    legend.innerHTML = "";
    $("donutTotal").textContent = compactMoney(totalSpent);
    $("topCategoryTag").textContent = sorted.length
        ? `Top: ${categoryIcon(sorted[0][0])} ${sorted[0][0]}`
        : "Top: â€”";

    const svgNS = "http://www.w3.org/2000/svg";
    const radius = 44;
    const circumference = 2 * Math.PI * radius;

    const bgCircle = document.createElementNS(svgNS, "circle");
    bgCircle.setAttribute("cx", "60");
    bgCircle.setAttribute("cy", "60");
    bgCircle.setAttribute("r", String(radius));
    bgCircle.setAttribute("fill", "none");
    bgCircle.setAttribute("stroke", "var(--surface-soft)");
    bgCircle.setAttribute("stroke-width", "18");
    svg.appendChild(bgCircle);

    if (!sorted.length || totalSpent <= 0) {
        legend.innerHTML = '<div class="meta-text">Add expenses to see your breakdown.</div>';
        return;
    }

    let offset = 0;

    sorted.forEach(([category, amount], idx) => {
        const color = CHART_COLORS[idx % CHART_COLORS.length];
        const fraction = amount / totalSpent;
        const dash = fraction * circumference;

        const circle = document.createElementNS(svgNS, "circle");
        circle.setAttribute("cx", "60");
        circle.setAttribute("cy", "60");
        circle.setAttribute("r", String(radius));
        circle.setAttribute("fill", "none");
        circle.setAttribute("stroke", color);
        circle.setAttribute("stroke-width", "18");
        circle.setAttribute("stroke-dasharray", `${dash} ${circumference}`);
        circle.setAttribute("stroke-dashoffset", String(-offset));
        svg.appendChild(circle);
        offset += dash;

        if (idx < 6) {
            const pct = Math.round(fraction * 100);
            const item = document.createElement("div");
            item.className = "legend-item";

            const dot = document.createElement("span");
            dot.className = "legend-dot";
            dot.style.background = color;

            const name = document.createElement("span");
            name.textContent = `${categoryIcon(category)} ${category}`;

            const val = document.createElement("strong");
            val.textContent = compactMoney(amount);
            const pctSpan = document.createElement("span");
            pctSpan.className = "legend-pct";
            pctSpan.textContent = `${pct}%`;
            val.appendChild(pctSpan);

            item.append(dot, name, val);
            legend.appendChild(item);
        }
    });
}

function updateWeeklyChart() {
    const container = $("weeklyChart");
    container.innerHTML = "";

    const weekdayNames = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    const dayTotals = [];

    for (let i = 6; i >= 0; i--) {
        const key = dateOffsetLocal(i);
        const dt = new Date(key + "T00:00:00");
        const sum = transactions
            .filter(t => t.type === "expense" && t.date === key)
            .reduce((acc, t) => acc + t.amount, 0);
        dayTotals.push({
            label: i === 0 ? "Today" : weekdayNames[dt.getDay()],
            sum,
            isToday: i === 0
        });
    }

    const max = Math.max(...dayTotals.map(d => d.sum), 1);

    dayTotals.forEach(d => {
        const col = document.createElement("div");
        col.className = "bar-col";

        const val = document.createElement("div");
        val.className = "bar-value";
        val.textContent = d.sum > 0 ? compactMoney(d.sum) : "";

        const track = document.createElement("div");
        track.className = "bar-track";

        const fill = document.createElement("div");
        fill.className = d.isToday ? "bar-fill today" : "bar-fill";
        fill.style.height = d.sum > 0 ? `${Math.max((d.sum / max) * 100, 8)}%` : "0%";
        fill.title = `${d.label}: ${money(d.sum)}`;

        track.appendChild(fill);

        const day = document.createElement("div");
        day.className = "bar-day";
        day.textContent = d.label;

        col.append(val, track, day);
        container.appendChild(col);
    });
}

function displayTransactions() {
    const history = $("history");
    history.innerHTML = "";

    const search = $("search").value.toLowerCase();
    const filter = $("filter").value;
    const category = $("categoryFilter").value;
    const month = $("monthFilter").value;
    const sortOrder = $("sortOrder").value;

    const filtered = transactions
        .filter(t => {
            const matchesSearch =
                (t.category + " " + (t.note || "") + " " + (t.mode || ""))
                    .toLowerCase()
                    .includes(search);
            const matchesType = filter === "all" || t.type === filter;
            const matchesCategory = category === "all" || t.category === category;
            const matchesMonth = !month || String(t.date || "").startsWith(month);
            return matchesSearch && matchesType && matchesCategory && matchesMonth;
        })
        .sort((a, b) => {
            if (sortOrder === "oldest") {
                const diff = String(a.date || "").localeCompare(String(b.date || ""));
                return diff !== 0 ? diff : a.id - b.id;
            }
            if (sortOrder === "highest") return b.amount - a.amount;
            if (sortOrder === "lowest") return a.amount - b.amount;
            const diff = String(b.date || "").localeCompare(String(a.date || ""));
            return diff !== 0 ? diff : b.id - a.id;
        });

    $("filteredCountTag").textContent = `${filtered.length} shown`;
    const select = $("categoryFilter");
    const selectedCategory = select.value;
    const categories = [...new Set(transactions.map(tx => tx.category).filter(Boolean))].sort();
    select.innerHTML = '<option value="all">All Categories</option>';
    categories.forEach(value => { const option = document.createElement("option"); option.value = value; option.textContent = value; select.appendChild(option); });
    select.value = categories.includes(selectedCategory) ? selectedCategory : "all";
    $("emptyMessage").style.display = filtered.length ? "none" : "block";

    filtered.forEach(t => {
        const tr = document.createElement("tr");
        if (highlightedIds.has(t.id)) tr.className = "row-highlight";

        const tdDate = document.createElement("td");
        tdDate.textContent = t.date;

        const tdType = document.createElement("td");
        const typeBadge = document.createElement("span");
        typeBadge.className = `badge ${t.type}`;
        typeBadge.textContent = t.type === "income" ? "â†— Income" : "â†˜ Expense";
        tdType.appendChild(typeBadge);

        const tdCat = document.createElement("td");
        tdCat.textContent = `${categoryIcon(t.category)} ${t.category}`;

        const tdMode = document.createElement("td");
        const modeBadge = document.createElement("span");
        modeBadge.className = "badge mode";
        modeBadge.textContent = t.mode || "Cash";
        tdMode.appendChild(modeBadge);

        const tdAmount = document.createElement("td");
        tdAmount.className = `amount-cell ${t.type}`;
        tdAmount.textContent = (t.type === "income" ? "+" : "-") + money(t.amount);

        const tdNote = document.createElement("td");
        tdNote.textContent = t.note || "â€”";

        const tdAction = document.createElement("td");
        const edit = document.createElement("button");
        edit.type = "button";
        edit.textContent = "Edit";
        edit.className = "action-btn edit";
        edit.onclick = () => editTransaction(t.id);

        const del = document.createElement("button");
        del.type = "button";
        del.textContent = "Delete";
        del.className = "action-btn delete";
        del.onclick = () => deleteTransaction(t.id);

        tdAction.append(edit, del);
        tr.append(tdDate, tdType, tdCat, tdMode, tdAmount, tdNote, tdAction);
        history.appendChild(tr);
    });
}

function addTransactionRecord(tx, highlight = false) {
    const amount = Number(tx.amount);
    if (!Number.isFinite(amount) || amount <= 0) return null;

    const record = {
        id: tx.id || nextId(),
        type: tx.type === "income" ? "income" : "expense",
        category: String(tx.category || "Other").trim() || "Other",
        amount: Math.round(amount * 100) / 100,
        date: isValidDateString(tx.date) ? tx.date : todayLocal(),
        mode: String(tx.mode || "Cash").trim() || "Cash",
        note: String(tx.note || "").trim()
    };

    transactions.push(record);

    if (highlight) {
        highlightedIds.add(record.id);
        setTimeout(() => highlightedIds.delete(record.id), 2500);
    }

    return record;
}

// Form & Quick-Add Events
$("category").addEventListener("change", () => toggleCustomCategory(true));
$("cancelEditBtn").addEventListener("click", resetFormState);

$("quickChips").addEventListener("click", async e => {
    const chip = e.target.closest(".quick-chip");
    if (!chip) return;

    try {
    const saved = await saveTransaction({
        type: chip.dataset.type,
        category: chip.dataset.category,
        amount: Number(chip.dataset.amount),
        date: todayLocal(),
        note: chip.dataset.note
    });
    const added = addTransactionRecord({ ...saved, date: saved.transaction_date, note: saved.description }, true);

    if (added) {
        saveData();
        updateDashboard();
        displayTransactions();
        showToast(`âš¡ Added ${added.note}: ${money(added.amount)}`);
    }
    } catch (err) { showToast(err.message); }
});

$("transactionForm").addEventListener("submit", async function(e) {
    e.preventDefault();

    const amount = Number($("amountInput").value);
    if (!Number.isFinite(amount) || amount <= 0) {
        alert("Please enter a valid amount.");
        return;
    }

    const selectedCategory = $("category").value;
    let finalCategory = selectedCategory;

    if (selectedCategory === "Other") {
        finalCategory = $("customCategory").value.trim();
        if (!finalCategory) {
            alert("Please enter a custom category.");
            $("customCategory").focus();
            return;
        }
    }

    const mode = $("paymentMode").value || "Cash";

    try {
        const saved = await saveTransaction({ type: $("type").value, category: finalCategory, amount,
            date: $("date").value, mode, note: $("note").value.trim() }, editingId);
        const record = { ...saved, date: saved.transaction_date, note: saved.description, mode: saved.payment_mode || mode };
        if (editingId !== null) transactions = transactions.map(t => t.id === editingId ? record : t);
        else addTransactionRecord(record, true);
        showToast(`${editingId !== null ? "Updated" : "Added"} ${finalCategory} (${money(amount)})`);
        updateDashboard(); displayTransactions(); resetFormState();
    } catch (err) { showToast(err.message); }
});

function editTransaction(id) {
    const t = transactions.find(item => item.id === id);
    if (!t) return;

    editingId = id;
    $("type").value = t.type;

    if (getPresetCategories().includes(t.category)) {
        $("category").value = t.category;
        toggleCustomCategory(false);
    } else {
        $("category").value = "Other";
        toggleCustomCategory(false);
        $("customCategory").value = t.category;
    }

    $("amountInput").value = t.amount;
    $("date").value = t.date;
    $("paymentMode").value = t.mode || "Cash";
    $("note").value = t.note || "";

    $("submitBtn").textContent = "Update Transaction";
    $("cancelEditBtn").classList.remove("hidden");
    $("transactionForm").scrollIntoView({ behavior: "smooth", block: "center" });
}

async function deleteTransaction(id, skipConfirm = false) {
    if (!skipConfirm && !confirm("Delete this transaction?")) return;
    try { await api(`/api/transactions/${encodeURIComponent(id)}`, { method: "DELETE" }); }
    catch (err) { showToast(err.message); return; }
    transactions = transactions.filter(t => t.id !== id);
    if (editingId === id) resetFormState();

    saveData();
    updateDashboard();
    displayTransactions();
}

$("saveBudget").addEventListener("click", async () => {
    const value = Number($("budgetInput").value);
    if (!Number.isFinite(value) || value < 0) {
        alert("Enter a valid budget.");
        return;
    }
    try { await api("/api/budget", { method: "PUT", body: JSON.stringify({ budget: value }) });
        budget = Math.round(value * 100) / 100; updateBudget(); showToast(`Budget saved: ${money(budget)}`);
    } catch (err) { showToast(err.message); }
});

$("saveGoalBtn").addEventListener("click", async () => {
    const name = $("goalNameInput").value.trim();
    const target = Number($("goalTargetInput").value);
    if (!Number.isFinite(target) || target < 0) {
        alert("Enter a valid savings target.");
        return;
    }
    try {
        if (target === 0) {
            await api("/api/goals", { method: "DELETE" });
            savingsGoal = { name: "", target: 0 }; updateDashboard(); showToast("Goal cleared."); return;
        }
        await api("/api/goals", { method: "PUT", body: JSON.stringify({ goal_name: name, target_amount: target }) });
        savingsGoal = { name, target: Math.round(target * 100) / 100 }; updateDashboard();
        showToast(`Goal saved: ${name} (${money(target)})`);
    } catch (err) { showToast(err.message); }
});

["search", "filter", "categoryFilter", "monthFilter", "sortOrder"].forEach(id => {
    $(id).addEventListener(id === "search" ? "input" : "change", displayTransactions);
});

$("exportBtn").addEventListener("click", () => {
    if (!transactions.length) {
        alert("No transactions to export yet.");
        return;
    }
    const rows = [
        ["Date", "Type", "Category", "Mode", "Amount", "Note"],
        ...transactions.map(t => [
            t.date, t.type, t.category, t.mode || "Cash", t.amount, t.note || ""
        ])
    ];
    const csv = rows.map(row =>
        row.map(value => '"' + String(value).replace(/"/g, '""') + '"').join(",")
    ).join("\n");

    const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "my-expenses.csv";
    link.click();
    URL.revokeObjectURL(url);
    showToast("Exported my-expenses.csv");
});

$("clearAllBtn").addEventListener("click", async () => {
    if (!confirm("Clear all of your transactions, budget, and savings goal?")) return;
    try {
        await api("/api/data", { method: "DELETE" });
        transactions = []; budget = 0; savingsGoal = { name: "", target: 0 };
        resetFormState(); updateDashboard(); displayTransactions(); showToast("Your account data was cleared.");
    } catch (err) { showToast(err.message); }
});

// Prompt chips
document.querySelectorAll(".prompt-chip").forEach(chip => {
    chip.addEventListener("click", () => sendAssistantMessage(chip.dataset.prompt));
});

// ==============================
// SMART CALCULATOR (no eval!)
// ==============================
let calcExpr = "";
let calcLastValue = 0;

function safeEvalArithmetic(rawExpr) {
    const expr = String(rawExpr || "")
        .replace(/Ã—/g, "*")
        .replace(/Ã·/g, "/")
        .replace(/âˆ’/g, "-")
        .replace(/\s+/g, "");

    if (!expr) return 0;
    if (!/^[0-9+\-*/.%()]+$/.test(expr)) return NaN;

    // Convert trailing % (e.g. 200*10% -> 200*(10/100))
    const normalized = expr.replace(/(\d+(?:\.\d+)?)%/g, "($1/100)");

    // Tokenize
    const tokens = [];
    let i = 0;
    while (i < normalized.length) {
        const ch = normalized[i];
        if (/[0-9.]/.test(ch)) {
            let num = "";
            while (i < normalized.length && /[0-9.]/.test(normalized[i])) {
                num += normalized[i++];
            }
            if ((num.match(/\./g) || []).length > 1) return NaN;
            tokens.push({ type: "num", value: parseFloat(num) });
        } else if ("+-*/()".includes(ch)) {
            tokens.push({ type: "op", value: ch });
            i++;
        } else {
            return NaN;
        }
    }

    // Recursive descent parser
    let pos = 0;
    function peek() { return tokens[pos]; }
    function consume() { return tokens[pos++]; }

    function parseExpr() {
        let left = parseTerm();
        while (peek() && peek().type === "op" && (peek().value === "+" || peek().value === "-")) {
            const op = consume().value;
            const right = parseTerm();
            left = op === "+" ? left + right : left - right;
        }
        return left;
    }

    function parseTerm() {
        let left = parseFactor();
        while (peek() && peek().type === "op" && (peek().value === "*" || peek().value === "/")) {
            const op = consume().value;
            const right = parseFactor();
            if (op === "/") {
                if (right === 0) return NaN;
                left = left / right;
            } else {
                left = left * right;
            }
        }
        return left;
    }

    function parseFactor() {
        const tok = peek();
        if (!tok) return NaN;
        if (tok.type === "op" && (tok.value === "+" || tok.value === "-")) {
            consume();
            const val = parseFactor();
            return tok.value === "-" ? -val : val;
        }
        if (tok.type === "op" && tok.value === "(") {
            consume();
            const val = parseExpr();
            if (!peek() || peek().value !== ")") return NaN;
            consume();
            return val;
        }
        if (tok.type === "num") {
            consume();
            return tok.value;
        }
        return NaN;
    }

    const result = parseExpr();
    if (pos !== tokens.length || !Number.isFinite(result)) return NaN;
    return Math.round(result * 10000) / 10000;
}

function formatCalcExprDisplay(expr) {
    return (expr || "0")
        .replace(/\*/g, " Ã— ")
        .replace(/\//g, " Ã· ")
        .replace(/(?<!^)\+/g, " + ")
        .replace(/(?<!^)-/g, " âˆ’ ");
}

function renderCalc() {
    $("calcExpr").textContent = formatCalcExprDisplay(calcExpr);
    if (!calcExpr) {
        calcLastValue = 0;
        $("calcResult").textContent = "= 0";
        return;
    }
    const preview = safeEvalArithmetic(calcExpr);
    if (Number.isFinite(preview)) {
        calcLastValue = preview;
        $("calcResult").textContent = "= " + preview.toLocaleString("en-IN", { maximumFractionDigits: 2 });
    } else {
        $("calcResult").textContent = "...";
    }
}

function renderCalcHistory() {
    const box = $("calcHistory");
    box.innerHTML = "";
    calcHistory.slice(0, 5).forEach(entry => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "calc-hist-item";
        const left = document.createElement("span");
        left.textContent = entry.expr;
        const right = document.createElement("strong");
        right.textContent = "= " + entry.result;
        btn.append(left, right);
        btn.onclick = () => {
            calcExpr = String(entry.result);
            renderCalc();
        };
        box.appendChild(btn);
    });
}

function pushCalcHistory(expr, result) {
    const label = formatCalcExprDisplay(expr).trim();
    if (!label || !Number.isFinite(result)) return;
    calcHistory = [{ expr: label, result: Math.round(result * 100) / 100 }, ...calcHistory].slice(0, 5);
    localStorage.setItem("calcHistory", JSON.stringify(calcHistory));
    renderCalcHistory();
}

function handleCalcKey(key) {
    if (key === "C") {
        calcExpr = "";
    } else if (key === "BACK") {
        calcExpr = calcExpr.slice(0, -1);
    } else if (key === "=") {
        const val = safeEvalArithmetic(calcExpr);
        if (Number.isFinite(val)) {
            pushCalcHistory(calcExpr, val);
            calcExpr = String(Math.round(val * 100) / 100);
        }
    } else if (key === ".") {
        const lastNum = calcExpr.split(/[+\-*/%]/).pop() || "";
        if (!lastNum.includes(".")) {
            calcExpr += lastNum ? "." : "0.";
        }
    } else if ("+-*/%".includes(key)) {
        if (!calcExpr && key !== "-") return;
        if (/[+\-*/]$/.test(calcExpr) && key !== "%") {
            calcExpr = calcExpr.slice(0, -1) + key;
        } else {
            calcExpr += key;
        }
    } else if (/^[0-9]$/.test(key)) {
        calcExpr += key;
    }
    renderCalc();
}

function openCalculator() {
    if (!calcExpr && Number($("amountInput").value) > 0) {
        calcExpr = String($("amountInput").value);
    }
    $("calcModal").classList.remove("hidden");
    renderCalc();
    renderCalcHistory();
}

function closeCalculator() {
    $("calcModal").classList.add("hidden");
}

$("openCalcBtn").addEventListener("click", openCalculator);
$("fieldCalcBtn").addEventListener("click", openCalculator);
$("closeCalcBtn").addEventListener("click", closeCalculator);
$("calcBackdrop").addEventListener("click", closeCalculator);

$("calcGrid").addEventListener("click", e => {
    const btn = e.target.closest(".calc-key");
    if (!btn) return;
    handleCalcKey(btn.dataset.key);
});

document.querySelectorAll(".split-btn").forEach(btn => {
    btn.addEventListener("click", () => {
        const divisor = Number(btn.dataset.split);
        const current = safeEvalArithmetic(calcExpr);
        if (!Number.isFinite(current) || current <= 0) {
            showToast("Enter an amount first to split.");
            return;
        }
        const splitVal = Math.round((current / divisor) * 100) / 100;
        pushCalcHistory(`${current} Ã· ${divisor}`, splitVal);
        calcExpr = String(splitVal);
        renderCalc();
        showToast(`Split Ã·${divisor} = ${money(splitVal)} each`);
    });
});

$("useCalcAmountBtn").addEventListener("click", () => {
    const val = safeEvalArithmetic(calcExpr);
    if (!Number.isFinite(val) || val <= 0) {
        showToast("Calculate a positive amount first.");
        return;
    }
    const rounded = Math.round(val * 100) / 100;
    $("amountInput").value = rounded;
    closeCalculator();
    $("amountInput").focus();
    showToast(`Applied ${money(rounded)} to Amount`);
});

document.addEventListener("keydown", e => {
    if ($("calcModal").classList.contains("hidden")) return;
    if (e.key === "Escape") {
        closeCalculator();
    } else if (/^[0-9+\-*/%.]$/.test(e.key)) {
        e.preventDefault();
        handleCalcKey(e.key);
    } else if (e.key === "Enter" || e.key === "=") {
        e.preventDefault();
        handleCalcKey("=");
    } else if (e.key === "Backspace") {
        e.preventDefault();
        handleCalcKey("BACK");
    } else if (e.key === "Delete") {
        e.preventDefault();
        handleCalcKey("C");
    }
});

// ==============================
// AI VOICE ASSISTANT
// ==============================
let voiceReplyEnabled = true;
let recognition = null;
let isListening = false;
let submittedThisSession = false;

const SpeechRecognition =
    window.SpeechRecognition || window.webkitSpeechRecognition;

if ("speechSynthesis" in window && "onvoiceschanged" in window.speechSynthesis) {
    window.speechSynthesis.onvoiceschanged = () => {
        window.speechSynthesis.getVoices();
    };
}

function setAssistantStatus(text) {
    $("assistantStatus").textContent = text;
}

function appendChatMessage(role, text, addedRecords = [], metaNote = "") {
    const box = $("chatMessages");
    const msg = document.createElement("div");
    msg.className = "chat-msg " + role;
    msg.textContent = text;

    addedRecords.forEach(item => {
        const badge = document.createElement("span");
        badge.className = "chat-badge";

        const label = document.createElement("span");
        label.textContent = item.label;
        badge.appendChild(label);

        if (item.txId !== undefined) {
            const undoBtn = document.createElement("button");
            undoBtn.type = "button";
            undoBtn.className = "undo-btn";
            undoBtn.textContent = "Undo";
            undoBtn.onclick = () => {
                deleteTransaction(item.txId, true);
                undoBtn.disabled = true;
                undoBtn.textContent = "Undone";
                label.style.textDecoration = "line-through";
                showToast("Transaction removed.");
            };
            badge.appendChild(undoBtn);
        }

        msg.appendChild(badge);
    });

    if (metaNote) {
        const note = document.createElement("span");
        note.className = "source-note";
        note.textContent = metaNote;
        msg.appendChild(note);
    }

    box.appendChild(msg);
    box.scrollTop = box.scrollHeight;
}

function speakText(text, lang) {
    if (!voiceReplyEnabled || !("speechSynthesis" in window)) return;

    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = lang || $("voiceLang").value;

    const voices = window.speechSynthesis.getVoices();
    const langPrefix = utterance.lang.split("-")[0];
    const match =
        voices.find(v => v.lang === utterance.lang) ||
        voices.find(v => v.lang.startsWith(langPrefix));
    if (match) utterance.voice = match;

    window.speechSynthesis.speak(utterance);
}

function applyAssistantActions(data) {
    const actions = Array.isArray(data.actions)
        ? data.actions
        : data.action
            ? [data.action]
            : [];

    const action = actions.find(item => item?.type === "add_transaction" && item.transaction);
    if (!action) return [];
    const tx = action.transaction;
    $("type").value = tx.type === "income" ? "income" : "expense";
    if (getPresetCategories().includes(tx.category)) { $("category").value = tx.category; toggleCustomCategory(false); }
    else { $("category").value = "Other"; toggleCustomCategory(false); $("customCategory").value = tx.category || ""; }
    $("amountInput").value = tx.amount || ""; $("date").value = tx.date || todayLocal(); $("note").value = tx.note || "";
    $("transactionForm").scrollIntoView({ behavior: "smooth", block: "center" });
    showToast("Draft ready. Review the fields and choose Add Transaction to save.");
    return [{ label: "Draft filled for review; not saved yet." }];
}

async function sendAssistantMessage(rawText) {
    const message = String(rawText || "").trim();
    if (!message || isSendingAssistant) return;

    isSendingAssistant = true;
    const language = $("voiceLang").value;
    appendChatMessage("user", message);
    $("assistantInput").value = "";
    $("assistantSendBtn").disabled = true;
    setAssistantStatus("Processing...");

    try {
        const data = await api("/ask", {
            method: "POST",
            body: JSON.stringify({
                message,
                language,
                today: todayLocal()
            })
        });

        const badges = applyAssistantActions(data);
        const reply = data.reply || "Done.";
        const metaNote =
            data.source === "local"
                ? "Logged via quick offline parser."
                : "";

        appendChatMessage("ai", reply, badges, metaNote);
        setAssistantStatus("Ready â€” tap Speak or type below.");
        speakText(reply, language);
    } catch (err) {
        appendChatMessage("error", "Network error: " + err.message);
        setAssistantStatus("Network error â€” check that Flask is running.");
    } finally {
        isSendingAssistant = false;
        $("assistantSendBtn").disabled = false;
    }
}

$("assistantForm").addEventListener("submit", e => {
    e.preventDefault();
    sendAssistantMessage($("assistantInput").value);
});

$("speakToggleBtn").addEventListener("click", () => {
    voiceReplyEnabled = !voiceReplyEnabled;
    $("speakToggleBtn").textContent = voiceReplyEnabled
        ? "ðŸ”Š Voice: On"
        : "ðŸ”‡ Voice: Off";
    if (!voiceReplyEnabled && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
    }
});

function toggleVoiceRecognition() {
    if (!recognition) {
        $("assistantSection").scrollIntoView({ behavior: "smooth", block: "center" });
        $("assistantInput").focus();
        setAssistantStatus("Voice mic requires Chrome or Edge â€” type your message below.");
        return;
    }
    if (isListening) {
        recognition.stop();
        return;
    }
    if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
    }
    recognition.lang = $("voiceLang").value;
    try {
        recognition.start();
    } catch (err) {
        try {
            recognition.abort();
            setTimeout(() => recognition.start(), 120);
        } catch (retryErr) {
            setAssistantStatus("Could not start microphone: " + retryErr.message);
        }
    }
}

$("topMicBtn").addEventListener("click", () => {
    $("assistantSection").scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(toggleVoiceRecognition, 220);
});

if (!SpeechRecognition) {
    $("micBtn").disabled = true;
    $("micBtn").title = "Voice input requires Chrome or Edge.";
    setAssistantStatus("Voice mic needs Chrome/Edge â€” you can still type below.");
} else {
    recognition = new SpeechRecognition();
    recognition.continuous = false;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;

    recognition.onstart = () => {
        isListening = true;
        submittedThisSession = false;
        $("micBtn").classList.add("listening");
        $("micBtn").textContent = "â¹ Stop";
        $("topMicBtn").textContent = "â¹ Listening...";
        setAssistantStatus("Listening... speak now.");
    };

    recognition.onresult = event => {
        let fullTranscript = "";
        let hasFinal = false;

        for (let i = 0; i < event.results.length; i++) {
            fullTranscript += event.results[i][0].transcript;
            if (event.results[i].isFinal) hasFinal = true;
        }

        const cleaned = fullTranscript.trim();
        $("assistantInput").value = cleaned;
        if (cleaned) {
            setAssistantStatus(`Heard: "${cleaned}"`);
        }

        if (hasFinal && cleaned && !submittedThisSession) {
            submittedThisSession = true;
            sendAssistantMessage(cleaned);
        }
    };

    recognition.onerror = event => {
        const messages = {
            "not-allowed": "Microphone permission denied. Allow mic access in browser settings.",
            "no-speech": "No speech detected. Try again closer to the mic.",
            "audio-capture": "No microphone found on this device.",
            "network": "Speech recognition network error â€” try typing below."
        };
        setAssistantStatus(messages[event.error] || "Voice error: " + event.error);
    };

    recognition.onend = () => {
        isListening = false;
        $("micBtn").classList.remove("listening");
        $("micBtn").textContent = "ðŸŽ¤ Speak";
        $("topMicBtn").textContent = "ðŸŽ¤ Speak";

        const pending = $("assistantInput").value.trim();
        if (pending && !submittedThisSession) {
            submittedThisSession = true;
            sendAssistantMessage(pending);
        }
    };

    $("micBtn").addEventListener("click", toggleVoiceRecognition);
}

// Account access and initial dashboard setup
let authMode = "login";
$("authForm").addEventListener("submit", async event => {
    event.preventDefault();
    const email = $("authEmail").value.trim();
    const password = $("authPassword").value;
    const action = authMode === "register" ? "register" : "login";
    $("authSubmit").disabled = true;
    try {
        if (authMode === "recovery") {
            await api("/api/auth/password", { method: "PUT", body: JSON.stringify({ password, token: window.resetPasswordToken }) });
            history.replaceState(null, "", window.location.pathname);
            authMode = "login"; $("authPassword").value = "";
            await loadAccountData();
            return;
        }
        const result = await api(`/api/auth/${action}`, { method: "POST", body: JSON.stringify({ email, password }) });
        await loadAccountData();
    } catch (err) { $("authMessage").textContent = err.message; }
    finally { $("authSubmit").disabled = false; }
});

$("registerBtn").addEventListener("click", () => {
    authMode = authMode === "register" ? "login" : "register";
    $("authSubmit").textContent = authMode === "register" ? "Create account" : "Sign in";
    $("authPassword").autocomplete = authMode === "register" ? "new-password" : "current-password";
    $("authMessage").textContent = authMode === "register" ? "Create your private account." : "Sign in to open your private dashboard.";
});

$("forgotBtn").addEventListener("click", async () => {
    const email = $("authEmail").value.trim();
    if (!email) { $("authMessage").textContent = "Enter your email first, then choose Forgot password."; return; }
    try {
        const result = await api("/api/auth/reset", { method: "POST", body: JSON.stringify({ email }) });
        $("authMessage").textContent = result.message || "A reset link was sent if the account exists.";
    } catch (err) { $("authMessage").textContent = err.message; }
});

$("logoutBtn").addEventListener("click", async () => {
    try { await api("/api/auth/logout", { method: "POST", body: "{}" }); } catch (_) { /* clear local session regardless */ }
    transactions = []; budget = 0; showAuth();
});

const resetToken = new URLSearchParams(window.location.hash.slice(1)).get("reset");
if (resetToken) {
    window.resetPasswordToken = resetToken;
    authMode = "recovery";
    $("authEmail").required = false;
    $("authEmail").classList.add("hidden");
    document.querySelector('label[for="authEmail"]').classList.add("hidden");
    $("authMessage").textContent = "Choose a new password for your account.";
    $("authSubmit").textContent = "Update password";
    $("registerBtn").classList.add("hidden"); $("forgotBtn").classList.add("hidden");
    showAuth("Choose a new password for your account.");
}

applyTheme(localStorage.getItem("theme") || "light");
$("date").value = todayLocal();
toggleCustomCategory(false);
renderCalcHistory();
updateDashboard();
displayTransactions();
api("/api/auth/me").then(state => state.authenticated ? loadAccountData() : showAuth()).catch(() => showAuth());

