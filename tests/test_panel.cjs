// Run from the N.E.K.O root with the plugin-manager development dependencies installed.
const fs = require("fs")
const path = require("path")
const Module = require("module")
const { createRequire } = Module
const root = path.resolve(__dirname, "..")
const repo = process.env.NEKO_SOUS_HOST_ROOT || path.resolve(root, "../../..")
const requireFrontend = createRequire(path.join(repo, "frontend/plugin-manager/package.json"))
const { chromium } = requireFrontend("playwright")

async function buildRuntime() {
  const entry = path.join(repo, "frontend/plugin-manager/src/components/plugin/hosted/tsxRuntime.ts")
  let esbuild
  try { esbuild = requireFrontend("esbuild") } catch (error) {
    if (error.code !== "MODULE_NOT_FOUND") throw error
  }
  if (!esbuild) {
    // Newer Vite uses Rolldown and no longer installs Esbuild.
    const { rolldown } = requireFrontend("rolldown")
    const bundle = await rolldown({ input: entry, platform: "node", resolve: { alias: { "@": path.join(repo, "frontend/plugin-manager/src") } }, plugins: [{
      name: "raw", resolveId(source, importer) {
        if (source.endsWith("?raw") && importer) return path.resolve(path.dirname(importer), source)
      }, load(id) {
        if (id.endsWith("?raw")) return `export default ${JSON.stringify(fs.readFileSync(id.slice(0, -4), "utf8"))}`
      },
    }] })
    try {
      const output = await bundle.generate({ format: "cjs", codeSplitting: false })
      return output.output[0].code
    } finally { await bundle.close() }
  }
  const built = await esbuild.build({
    entryPoints: [entry],
    alias: { "@": path.join(repo, "frontend/plugin-manager/src") },
    bundle: true, platform: "node", format: "cjs", write: false,
    plugins: [{ name: "raw", setup(build) {
      build.onResolve({ filter: /\?raw$/ }, args => ({
        path: path.resolve(args.resolveDir, args.path.slice(0, -4)), namespace: "raw",
      }))
      build.onLoad({ filter: /.*/, namespace: "raw" }, args => ({
        contents: fs.readFileSync(args.path, "utf8"), loader: "text",
      }))
    } }],
  })
  return built.outputFiles[0].text
}

async function checkHostedModal(browser, html, messages, errors) {
  const page = await browser.newPage({ viewport: { width: 960, height: 760 } })
  page.on("pageerror", error => errors.push(error.message))
  try {
    await page.route("http://host.test/", route => route.fulfill({ contentType: "text/html", body: `<style>
      body { margin: 0 }
      #viewport { position: absolute; top: 90px; left: 190px; right: 0; bottom: 0; overflow: auto; scrollbar-width: none }
      iframe { display: block; width: 100%; height: 1500px; border: 0 }
      </style><div id="viewport"><iframe id="hosted" name="hosted" sandbox="allow-scripts allow-forms"></iframe></div>` }))
    await page.goto("http://host.test/")
    await page.locator("#hosted").evaluate((iframe, content) => { iframe.srcdoc = content }, html)
    const frame = page.frameLocator("#hosted")
    await frame.getByRole("button", { name: messages["profile.edit"], exact: true }).waitFor()
    await page.frame({ name: "hosted" }).evaluate(() => {
      window.NekoUiKit.api.refresh = async () => ({})
      window.NekoUiKit.api.call = async () => ({ result: { last_error: { id: "not-running", code: "game_not_running" } } })
    })
    const dialog = frame.getByRole("dialog")
    const viewport = page.locator("#viewport")
    async function assertCentered(label) {
      await dialog.waitFor()
      let bounds, visible
      for (let attempt = 0; attempt < 30; attempt++) {
        [bounds, visible] = await Promise.all([dialog.boundingBox(), viewport.boundingBox()])
        if (bounds && visible &&
          Math.abs(bounds.x + bounds.width / 2 - (visible.x + visible.width / 2)) <= 3 &&
          Math.abs(bounds.y + bounds.height / 2 - (visible.y + visible.height / 2)) <= 3 &&
          bounds.y >= visible.y && bounds.y + bounds.height <= visible.y + visible.height + 1 &&
          bounds.x >= visible.x && bounds.x + bounds.width <= visible.x + visible.width + 1) return
        await page.waitForTimeout(50)
      }
      const scrollTop = await viewport.evaluate(element => element.scrollTop)
      const geometry = await page.frame({ name: "hosted" }).evaluate(() => {
        const panel = document.querySelector(".sous")
        return { style: panel.getAttribute("style"), viewport: [innerWidth, innerHeight],
          backdrop: document.querySelector(".sous-viewport-modal").getBoundingClientRect().toJSON(), scrollY }
      })
      throw new Error(`Modal not centered (${label}): ${JSON.stringify({ bounds, visible, scrollTop, geometry })}`)
    }
    await frame.getByRole("button", { name: messages["profile.edit"], exact: true }).click()
    await assertCentered("initial clipped iframe")
    if (await viewport.evaluate(element => element.scrollTop) > 1)
      throw new Error("Opening the modal unexpectedly scrolled the host")
    await viewport.evaluate(element => { element.scrollTop = 250 })
    await assertCentered("host scrolling")
    await page.setViewportSize({ width: 510, height: 360 })
    await assertCentered("small host viewport")
    if (!(await dialog.locator(".neko-modal-body").evaluate(element => element.scrollHeight > element.clientHeight)))
      throw new Error("Small viewport did not make the modal body scrollable")
    const save = frame.getByRole("button", { name: messages["actions.saveProfile"], exact: true })
    const saveBounds = await save.boundingBox()
    const viewBounds = await viewport.boundingBox()
    if (!saveBounds || !viewBounds || saveBounds.y + saveBounds.height > viewBounds.y + viewBounds.height)
      throw new Error("Save button clipped in small viewport")
    await frame.getByRole("button", { name: messages["profile.cancel"], exact: true }).click()
    await dialog.waitFor({ state: "hidden" })
    await page.setViewportSize({ width: 960, height: 760 })
    await viewport.evaluate(element => { element.scrollTop = 0 })
    await frame.getByRole("button", { name: messages["actions.connect"], exact: true }).click()
    await assertCentered("connection error")
    await frame.getByRole("button", { name: messages["actions.ok"], exact: true }).click()
    await dialog.waitFor({ state: "hidden" })
  } finally { await page.close() }
}

async function main() {
  const runtime = new Module(__filename)
  runtime.filename = __filename
  runtime.paths = module.paths
  runtime._compile(await buildRuntime(), __filename)
  global.window = { location: { origin: "http://localhost" } }
  const messages = Object.fromEntries(["en", "zh-CN"].map(locale => [
    locale, JSON.parse(fs.readFileSync(path.join(root, `i18n/${locale}.json`), "utf8")),
  ]))
  const base = {
    plugin: { id: "neko_sous", name: "NekoSous" },
    actions: [{ id: "connect", entry_id: "connect" }, { id: "disconnect", entry_id: "disconnect" },
      { id: "set_mode", entry_id: "set_mode" }, { id: "playmate_action", entry_id: "playmate_action" },
      { id: "save_playmate_profile", entry_id: "save_playmate_profile" }, { id: "detect_game_install", entry_id: "detect_game_install" },
      { id: "install_game_plugin", entry_id: "install_game_plugin" }],
    state: { game_state: "stopped", connection_state: "disconnected", desired: false,
      address: "ws://127.0.0.1:48930/neko", installation: { status: "unchecked", game_dir: "", framework: "unknown", plugin: "unknown" } },
  }
  const browser = await chromium.launch({ headless: true, channel: process.env.NEKO_SOUS_BROWSER_CHANNEL || undefined })
  try {
    const errors = []
    for (const locale of ["zh-CN", "en"]) {
      const page = await browser.newPage({ viewport: { width: 960, height: 760 } })
      page.on("pageerror", error => errors.push(error.message))
      const context = { ...base, i18n: { locale, default_locale: "en", messages } }
      const html = runtime.exports.buildHostedTsxDocument({
        source: fs.readFileSync(path.join(root, "ui/panel.tsx"), "utf8"), pluginId: "neko_sous",
        surface: { id: "main", kind: "panel", entry: "ui/panel.tsx" }, context, locale,
      })
      await page.setContent(html)
      await page.evaluate(() => {
        window.NekoUiKit.api.refresh = async () => ({})
        window.NekoUiKit.api.call = async (action, args) => {
          if (action === "detect_game_install" || action === "install_game_plugin") {
            const payload = window.__NEKO_PAYLOAD
            const game_dir = "D:\\Steam\\steamapps\\common\\Overcooked! 2"
            const manifest_path = "C:\\release\\install-manifest.json"
            let installation
            if (action === "detect_game_install") {
              if (args.game_dir !== "") throw new Error("Automatic detection should use Steam discovery")
              installation = { status: "ready", game_dir, framework: "missing", plugin: "missing" }
            } else {
              if (args.game_dir !== game_dir || args.manifest_path !== manifest_path) throw new Error("Incorrect installation request")
              installation = { status: "success", game_dir, manifest_path, framework: "installed", framework_version: "5.4.23.6",
                plugin: "installed", installed_version: "0.1.0", framework_installed: true }
            }
            window.__NekoRefreshHostedPayload({ ...payload, state: { ...payload.state, installation } })
            return { result: { installation } }
          }
          if (action === "save_playmate_profile") {
            if (args.name !== "Chef Test" || args.profile_url !== "https://example.com/chef" || !args.avatar.startsWith("data:image/png;base64,"))
              throw new Error("Incorrect uploaded profile")
            const payload = window.__NEKO_PAYLOAD
            window.__NekoRefreshHostedPayload({ ...payload, state: { ...payload.state, playmate_profile: args } })
            return { result: { playmate_profile: args } }
          }
          return { result: { last_error: { id: "not-running", code: "game_not_running" } } }
        }
      })
      if (!(await page.locator("body").innerText()).includes(messages[locale]["game.stopped"]))
        throw new Error("Missing localized game status")
      await page.getByRole("button", {name: messages[locale]["installer.autoDetect"], exact: true}).click()
      await page.getByRole("button", {name: messages[locale]["installer.installWithFramework"], exact: true}).waitFor()
      if (await page.getByLabel(messages[locale]["installer.gameDir"], {exact: true}).inputValue() !== "D:\\Steam\\steamapps\\common\\Overcooked! 2")
        throw new Error("Detected directory was not shown")
      await page.getByText(messages[locale]["installer.localSource"], {exact: true}).click()
      await page.getByLabel(messages[locale]["installer.manifestPath"], {exact: true}).fill("C:\\release\\install-manifest.json")
      await page.getByRole("button", {name: messages[locale]["installer.installWithFramework"], exact: true}).click()
      await page.getByText(messages[locale]["installer.successWithFramework"], {exact: true}).waitFor()
      if (!(await page.locator(".sous-install").innerText()).includes("v0.1.0")) throw new Error("Installed version not shown")
      if (!(await page.getByRole("radio").first().isDisabled())) throw new Error("Offline mode switch enabled")
      await page.getByRole("button", {name: messages[locale]["profile.edit"], exact: true}).click()
      await page.getByLabel(messages[locale]["profile.name"], {exact: true}).fill("Chef Test")
      await page.getByLabel(messages[locale]["profile.url"], {exact: true}).fill("https://example.com/chef")
      await page.locator('input[type="file"]').setInputFiles({ name: "avatar.png", mimeType: "image/png",
        buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAABFElEQVR4nO3XQRKCMAxGYU7jrbyLd3bjDtciYtOmfUn7Z4YlJe8bdXDbNGPmdn/slovet3mswdOAeIengegdHhZidHgYCDochaBjUQQ6EkWg41AEOgpFoGNQBDoCRaCXRxHopXEEemEUgF4WR6AXRQH+HfJ87U0Xfb4AWj/62QEuEZYGKP0hqXmg5/1e5wtAAAKwx88E8IEgAAEIoPoBGV+EBCAAAfgBWO6NcL4ABCCAb4CRf4bo80/jBSAAARQjjAbo8WJ0Gi+AQoTsAJfxAjB8FTJeRfECmBTBFC+AyRCq4mdBaIrPjuASnxXBNT4bQpf4LAhd46MjDImPijA0PhIEFn6cZcOPs2z4cZYN/zXLBWeZN4NIhzaqHrMRAAAAAElFTkSuQmCC", "base64") })
      await page.getByRole("button", {name: messages[locale]["profile.resetAvatar"], exact: true}).waitFor()
      if (process.env.NEKO_SOUS_PROFILE_SCREENSHOT && locale === "zh-CN")
        await page.screenshot({ path: process.env.NEKO_SOUS_PROFILE_SCREENSHOT, fullPage: true })
      await page.getByRole("button", {name: messages[locale]["actions.saveProfile"], exact: true}).click()
      await page.getByRole("dialog").waitFor({state:"hidden"})
      if (process.env.NEKO_SOUS_PROFILE_SAMPLE && locale === "zh-CN")
        fs.writeFileSync(process.env.NEKO_SOUS_PROFILE_SAMPLE, JSON.stringify(await page.evaluate(() => window.__NEKO_PAYLOAD.state.playmate_profile)))
      await page.getByRole("button", { name: messages[locale]["actions.connect"], exact: true }).click()
      await page.getByRole("dialog").waitFor()
      if (!(await page.getByRole("dialog").innerText()).includes(messages[locale]["errors.game_not_running"]))
        throw new Error("Wrong error modal")
      await page.getByRole("button", { name: messages[locale]["actions.ok"], exact: true }).click()
      await page.evaluate(context => window.__NekoRefreshHostedPayload({
        ...context, state: { ...context.state, game_state: "running", connection_state: "connected",
          desired: true, session_id: "123456789", server_version: "0.1.0", mode: "companion", mode_supported: true },
      }), context)
      if (!(await page.locator("body").innerText()).includes(messages[locale]["connection.connected"]))
        throw new Error("Missing connected status")
      if (!(await page.getByRole("button", {name: messages[locale]["installer.install"], exact: true}).isDisabled()))
        throw new Error("Installer enabled while game running")
      await page.evaluate(() => {
        window.NekoUiKit.api.call = async (action, args) => {
          if (action !== "set_mode" || args.mode !== "playmate") throw new Error("Wrong mode request")
          return new Promise(resolve => { window.__finishMode = result => { window.__modeConfirmed = true; resolve(result) } })
        }
        window.NekoUiKit.api.refresh = async () => {
          if (!window.__modeConfirmed) return
          const payload = window.__NEKO_PAYLOAD
          window.__NekoRefreshHostedPayload({ ...payload, state: { ...payload.state, mode: "playmate" } })
        }
      })
      const playmate = page.getByRole("radio", { name: new RegExp(messages[locale]["mode.playmate"]) })
      await playmate.click()
      if (await playmate.getAttribute("aria-checked") !== "false") throw new Error("Optimistic mode change")
      if (!(await playmate.isDisabled())) throw new Error("Mode switch not locked while awaiting confirmation")
      await page.evaluate(() => window.__finishMode({ result: { mode: "playmate" } }))
      await page.waitForFunction(() => document.querySelector('[role="radio"][aria-checked="true"]')?.textContent.includes(
        window.__NEKO_PAYLOAD.i18n.messages[window.__NEKO_PAYLOAD.locale]["mode.playmate"]))
      if (!(await page.locator("body").innerText()).includes(messages[locale]["playmate.upgrade"]))
        throw new Error("Legacy game does not show the playmate upgrade notice")
      await page.evaluate(() => {
        let payload = window.__NEKO_PAYLOAD
        const profile = { name: "N.E.K.O.", avatar: "playmate-avatar.png", profile_url: "https://example.com/profile" }
        function setChef(chef) {
          payload = { ...payload, state: { ...payload.state, playmate_supported: true, playmate_status: chef } }
          window.__NekoRefreshHostedPayload(payload)
        }
        window.__enableSkills = () => {
          payload = { ...payload, state: { ...payload.state, playmate_skills_supported: true } }
          setChef(payload.state.playmate_status)
        }
        function automaticChef(chef, skill, roundId) {
          return { ...chef, selected_skill: skill, round_id: roundId, input_ready: !!roundId,
            preparation: roundId && skill ? { state: "running", task: skill, round_id: roundId, request_id: "auto-" + roundId,
              phase: "fetch_Rice", order_id: 3 } : null }
        }
        window.__enableAutoSkill = () => {
          payload = { ...payload, state: { ...payload.state, playmate_auto_skill_supported: true } }
          setChef(automaticChef(payload.state.playmate_status, null, null))
        }
        window.__autoRound = (roundId) => {
          const chef = payload.state.playmate_status
          setChef(automaticChef(chef, chef.selected_skill, roundId))
        }
        setChef({ state: "idle", input_ready: false, holding_item: false, profile })
        window.NekoUiKit.api.refresh = async () => ({})
        window.NekoUiKit.api.call = async (action, args) => {
          if (action !== "playmate_action") throw new Error("Wrong playmate action")
          const joined = { state: "joined", round_id: "test-round", input_ready: true, preparation_ready: true, holding_item: false, profile }
          if (payload.state.playmate_auto_skill_supported && ["prepare_ingredients", "serve_orders", "fill_in", "auto_cook", "stop"].includes(args.action)) {
            const chef = payload.state.playmate_status
            setChef(automaticChef(chef, args.action === "stop" ? null : args.action, chef.round_id))
          }
          else if (args.action === "join") setChef(payload.state.playmate_auto_skill_supported
            ? automaticChef(joined, payload.state.playmate_status.selected_skill, null) : joined)
          else if (payload.state.playmate_skills_supported && ["prepare_ingredients", "serve_orders", "fill_in", "auto_cook"].includes(args.action))
            setChef({ ...joined, skill_ready: true, preparation_ready: false, preparation: { state: "running", task: args.action,
              round_id: "test-round", request_id: "skill-" + args.action, phase: "fetch_Rice", order_id: 3, assignment: "cooperate" } })
          else if (args.action === "auto_cook") setChef({ ...joined, preparation_ready: false, preparation: { state: "running", task: "auto_cook",
            round_id: "test-round", request_id: "task-1", phase: "fetch_Rice", order_id: 3, assignment: "cooperate", partner_action: "receive_ingredient" } })
          else if (args.action === "stop") setChef({ ...joined, preparation: { state: "cancelled", task: "auto_cook", request_id: "task-1", round_id: "test-round" } })
          else if (args.action === "leave") setChef({ state: "idle", input_ready: false, holding_item: false, profile })
          else throw new Error("Unexpected action: " + args.action)
          return { result: payload.state }
        }
      })
      const join = page.getByRole("button", { name: messages[locale]["playmate.join"], exact: true })
      const auto = page.getByRole("button", { name: messages[locale]["playmate.auto"], exact: true })
      const stop = page.getByRole("button", { name: messages[locale]["playmate.stop"], exact: true })
      const leave = page.getByRole("button", { name: messages[locale]["playmate.leave"], exact: true })
      await join.click()
      await auto.click()
      await page.getByText(messages[locale]["playmate.cooperation"], { exact: true }).waitFor()
      if (await page.getByRole("link", { name: "N.E.K.O." }).getAttribute("href") !== "https://example.com/profile")
        throw new Error("Missing profile URL")
      if (await auto.isEnabled()) throw new Error("Duplicate task action enabled")
      if (process.env.NEKO_SOUS_PLAYMATE_SCREENSHOT && locale === "zh-CN")
        await page.screenshot({ path: process.env.NEKO_SOUS_PLAYMATE_SCREENSHOT, fullPage: true })
      await page.setViewportSize({ width: 390, height: 780 })
      if (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2))
        throw new Error("Playmate mobile horizontal overflow")
      await page.setViewportSize({ width: 960, height: 760 })
      await stop.click()
      await page.evaluate(() => window.__enableSkills())
      const skillActions = ["prepare_ingredients", "serve_orders", "fill_in", "auto_cook"]
      for (const skill of skillActions) {
        const name = new RegExp("^" + messages[locale][`playmate.skill.${skill}`])
        const skillButton = page.getByRole("button", { name })
        await skillButton.click()
        await page.getByRole("button", { name, pressed: true }).waitFor()
      }
      await stop.click()
      await leave.click()
      await page.evaluate(() => window.__enableAutoSkill())
      const automaticGroup = page.getByRole("radiogroup", { name: messages[locale]["playmate.skills"] })
      const prepRadio = automaticGroup.getByRole("radio", { name: new RegExp("^" + messages[locale]["playmate.skill.prepare_ingredients"]) })
      const serveRadio = automaticGroup.getByRole("radio", { name: new RegExp("^" + messages[locale]["playmate.skill.serve_orders"]) })
      await prepRadio.click()
      await automaticGroup.getByRole("radio", { name: new RegExp("^" + messages[locale]["playmate.skill.prepare_ingredients"]), checked: true }).waitFor()
      await page.getByText(messages[locale]["playmate.skillWaitJoin"], { exact: true }).waitFor()
      await join.click()
      await page.getByText(messages[locale]["playmate.skillWaitRound"], { exact: true }).waitFor()
      await serveRadio.click()
      await automaticGroup.getByRole("radio", { name: new RegExp("^" + messages[locale]["playmate.skill.serve_orders"]), checked: true }).waitFor()
      if (await prepRadio.isChecked()) throw new Error("Multiple skills are selected")
      await page.evaluate(() => window.__autoRound("auto-round-1"))
      await page.locator(".sous-task-card").getByText(messages[locale]["playmate.taskState.running"], { exact: true }).waitFor()
      await page.evaluate(() => window.__autoRound(null))
      await page.getByText(messages[locale]["playmate.skillWaitRound"], { exact: true }).waitFor()
      if (!(await serveRadio.isChecked())) throw new Error("Leaving the round cleared the selection")
      await page.getByRole("button", {name: messages[locale]["playmate.skillDisable"], exact: true}).click()
      await page.getByText(messages[locale]["playmate.skillChoose"], { exact: true }).waitFor()
      if (await automaticGroup.getByRole("radio", { checked: true }).count()) throw new Error("Disabling left a skill selected")
      await leave.click()
      await page.evaluate(() => {
        const payload = window.__NEKO_PAYLOAD
        window.__NekoRefreshHostedPayload({ ...payload, state: { ...payload.state, connection_state: "reconnecting",
          mode: "companion", mode_supported: false, pending_mode: null } })
      })
      if (!(await playmate.isDisabled()) || await playmate.getAttribute("aria-checked") !== "false")
        throw new Error("Disconnect did not reset and disable mode switch")
      if (process.env.NEKO_SOUS_SCREENSHOT && locale === "zh-CN")
        await page.screenshot({ path: process.env.NEKO_SOUS_SCREENSHOT, fullPage: true })
      await page.setViewportSize({ width: 390, height: 780 })
      if (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2))
        throw new Error("Mobile horizontal overflow")
      await page.setViewportSize({ width: 960, height: 760 })
      console.log(`PASS Hosted TSX: ${locale}, connection and playmate actions, profile, error modal, status update, mobile layout`)
      await page.close()
      await checkHostedModal(browser, html, messages[locale], errors)
      console.log(`PASS Hosted modal centering: ${locale}, clipped iframe, host scrolling, small viewport, error modal`)
    }
    if (errors.length) throw new Error(errors.join("\n"))
  } finally { await browser.close() }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
