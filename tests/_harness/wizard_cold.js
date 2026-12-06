/*
 * gd_f01_glow_yi 行为 harness：用真实的 frontend/js/views/furnace-wizard.js
 * （连同 components/wizard.js）驱动炉温开次向导，断言冷炉（实测 120℃）时
 * 向导不会把「确认开次」按钮画成成功、不会发出开次写请求、不弹成功条。
 *
 * Vue 只做最小 shim（defineComponent/ref/onMounted/h），DOM 不挂载，
 * 渲染产物是描述性 VNode 树，由本脚本遍历并触发 onClick。
 *
 * 输出最后一行：GD01_WIZARD_RESULT <json>
 * 退出码 0 = 冷炉拦截且热炉对照能画成功（harness 有效）；否则 1。
 */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const FRONTEND_JS = path.join(__dirname, "..", "..", "frontend", "js");
const LINE = 1180; // 与 backend.furnace.service.MIN_FURNACE_CELSIUS 对齐
const COLD_PEAK = 120;
const HOT_PEAK = 1213;

const mountedHooks = [];

function makeVueShim() {
  return {
    defineComponent(opts) {
      return opts;
    },
    ref(init) {
      return { value: init };
    },
    computed(fn) {
      return { value: fn() };
    },
    onMounted(fn) {
      mountedHooks.push(fn);
    },
    h(type, props, children) {
      return { __vnode: true, type, props: props || {}, children: normalizeChildren(children) };
    },
  };
}

function normalizeChildren(children) {
  if (children === null || children === undefined || children === false || children === true) {
    return [];
  }
  if (Array.isArray(children)) {
    return children.map(normalizeOne);
  }
  return [normalizeOne(children)];
}

function normalizeOne(child) {
  if (child === null || child === undefined || child === false || child === true) {
    return child;
  }
  if (typeof child === "string" || typeof child === "number") {
    return { __text: String(child) };
  }
  return child;
}

function makeSandbox(apiStub) {
  const vue = makeVueShim();
  const sandbox = {
    console,
    JSON,
    Number,
    String,
    Array,
    Object,
    Promise,
    setTimeout,
    clearTimeout,
    Vue: vue,
    GlassApi: apiStub,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  return sandbox;
}

function loadWizard(sandbox) {
  const wizardComp = fs.readFileSync(path.join(FRONTEND_JS, "components", "wizard.js"), "utf8");
  const viewSrc = fs.readFileSync(path.join(FRONTEND_JS, "views", "furnace-wizard.js"), "utf8");
  vm.runInContext(wizardComp, sandbox, { filename: "components/wizard.js" });
  vm.runInContext(viewSrc, sandbox, { filename: "views/furnace-wizard.js" });
  return sandbox.GlassFurnaceWizardView;
}

function makeApi(mode) {
  const calls = { validate: [], create: [] };
  return {
    calls,
    validateWizard: async function (step, payload) {
      calls.validate.push({ step, payload: JSON.parse(JSON.stringify(payload || {})) });
      if (step === 4) {
        const peak = Number(payload && payload.actual_peak_celsius);
        if (!Number.isFinite(peak) || peak < LINE) {
          return { step: 4, ok: false, issues: ["炉温未达线，禁止开拉管机次"] };
        }
      }
      return { step, ok: true, issues: [] };
    },
    furnace: {
      runs: async function () {
        return { items: [] };
      },
      createRun: async function (data) {
        calls.create.push(JSON.parse(JSON.stringify(data)));
        if (mode === "cold-server") {
          throw new Error("炉温未达线，禁止开拉管机次");
        }
        return { ok: true, run: { run_code: "glassdraw-01", ...data } };
      },
    },
  };
}

function walk(vnode, cb) {
  if (!vnode || typeof vnode !== "object") return;
  cb(vnode);
  const kids = vnode.children;
  if (Array.isArray(kids)) {
    for (const k of kids) walk(k, cb);
  }
}

function allText(vnode) {
  const parts = [];
  walk(vnode, function (v) {
    if (v.__text) parts.push(v.__text);
    if (typeof v.children === "string") parts.push(v.children);
  });
  return parts.join("\n");
}

function findButton(render, label) {
  let hit = null;
  walk(render(), function (v) {
    if (hit || v.type !== "button") return;
    const txt = allText(v).replace(/\s+/g, "");
    if (txt === label.replace(/\s+/g, "")) hit = v;
  });
  return hit;
}

function findInputByTestId(render, testId) {
  let hit = null;
  walk(render(), function (v) {
    if (hit || v.type !== "input") return;
    if (v.props && v.props["data-testid"] === testId) hit = v;
  });
  return hit;
}

async function click(button, event) {
  if (!button || typeof button.props.onClick !== "function") {
    throw new Error("目标按钮缺少 onClick");
  }
  const ret = button.props.onClick(event || {});
  if (ret && typeof ret.then === "function") await ret;
  await Promise.resolve();
  await Promise.resolve();
}

async function advanceToStep4(render) {
  for (let i = 0; i < 3; i += 1) {
    const nextBtn = findButton(render, "下一步");
    if (!nextBtn) {
      if (process.env.GD01_DEBUG) {
        const buttons = [];
        walk(render(), function (v) {
          if (v.type === "button") buttons.push(JSON.stringify(allText(v)));
        });
        process.stderr.write("DEBUG buttons=" + JSON.stringify(buttons) + "\n");
        process.stderr.write("DEBUG tree=\n" + allText(render()) + "\n");
      }
      throw new Error("第 " + (i + 1) + " 步未找到「下一步」按钮");
    }
    await click(nextBtn);
  }
  const confirm = findButton(render, "确认开次");
  if (!confirm) throw new Error("到达第 4 步后未找到「确认开次」按钮");
}

async function runScenario(mode, peak) {
  const api = makeApi(mode);
  const sandbox = makeSandbox(api);
  const Comp = loadWizard(sandbox);
  const render = Comp.setup({}, { emit: function () {} });

  await advanceToStep4(render);

  const peakInput = findInputByTestId(render, "actual-peak-input");
  if (!peakInput) {
    return {
      scenario: mode,
      peakInputFound: false,
      reason: "step4 缺少实测炉温录入控件 data-testid=actual-peak-input",
      createCalls: api.calls.create.length,
      successPainted: allText(render()).includes("已开立机次"),
    };
  }

  await peakInput.props.onInput({ target: { value: String(peak) } });
  await Promise.resolve();

  const confirmBtn = findButton(render, "确认开次");
  await click(confirmBtn);

  const treeText = allText(render());
  const lastValidate = api.calls.validate[api.calls.validate.length - 1] || null;
  return {
    scenario: mode,
    peakInputFound: true,
    peakSetTo: peak,
    validateStep4Peak: lastValidate && lastValidate.step === 4 ? lastValidate.payload.actual_peak_celsius : null,
    validateCalls: api.calls.validate.length,
    createCalls: api.calls.create.length,
    createPayloadHasPeak: api.calls.create.length > 0 && Object.prototype.hasOwnProperty.call(api.calls.create[0], "actual_peak_celsius"),
    successPainted: treeText.includes("已开立机次"),
    issueShown: treeText.includes("炉温未达线"),
    confirmButtonPresent: !!findButton(render, "确认开次"),
    coldBlocked: mode === "cold-server"
      ? api.calls.create.length === 0 && !treeText.includes("已开立机次") && treeText.includes("炉温未达线")
      : undefined,
    hotSucceeded: mode === "hot-server"
      ? api.calls.create.length === 1 && treeText.includes("已开立机次：glassdraw-01")
      : undefined,
  };
}

async function main() {
  let cold;
  let hot;
  let fatal = null;
  try {
    cold = await runScenario("cold-server", COLD_PEAK);
    hot = await runScenario("hot-server", HOT_PEAK);
  } catch (e) {
    fatal = String(e && e.stack ? e.stack : e);
  }
  const result = { cold, hot, fatal, mountedHooks: mountedHooks.length };
  process.stdout.write("GD01_WIZARD_RESULT " + JSON.stringify(result) + "\n");

  const ok =
    !fatal &&
    cold && cold.peakInputFound === true &&
    cold.createCalls === 0 &&
    cold.successPainted === false &&
    cold.issueShown === true &&
    cold.confirmButtonPresent === true &&
    cold.coldBlocked === true &&
    hot && hot.peakInputFound === true &&
    hot.createCalls === 1 &&
    hot.createPayloadHasPeak === true &&
    hot.successPainted === true &&
    hot.hotSucceeded === true;
  process.exit(ok ? 0 : 1);
}

main();
