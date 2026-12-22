import { Button, Modal, Page, StatusBadge, useEffect, useRef, useState } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

const reminderCategories = ["delivery", "expiry", "failure", "combo", "fire", "ready", "overcooking",
  "mixing_ready", "mixing_warning", "mixing_ruined", "plates", "burned"] as const
const avatar = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAABFElEQVR4nO3XQRKCMAxGYU7jrbyLd3bjDtciYtOmfUn7Z4YlJe8bdXDbNGPmdn/slovet3mswdOAeIengegdHhZidHgYCDochaBjUQQ6EkWg41AEOgpFoGNQBDoCRaCXRxHopXEEemEUgF4WR6AXRQH+HfJ87U0Xfb4AWj/62QEuEZYGKP0hqXmg5/1e5wtAAAKwx88E8IEgAAEIoPoBGV+EBCAAAfgBWO6NcL4ABCCAb4CRf4bo80/jBSAAARQjjAbo8WJ0Gi+AQoTsAJfxAjB8FTJeRfECmBTBFC+AyRCq4mdBaIrPjuASnxXBNT4bQpf4LAhd46MjDImPijA0PhIEFn6cZcOPs2z4cZYN/zXLBWeZN4NIhzaqHrMRAAAAAElFTkSuQmCC"

type Problem = { id: string; code: string; detail?: string }
type Profile = { name: string; avatar: string; profile_url: string }
type Preparation = {
  state: string; task: string; round_id: string; request_id: string;
  reason?: string | null; phase?: string | null; order_id?: number | null;
  assignment?: string | null; partner_action?: string | null; partner_ingredient?: string | null;
  partner_position?: [number, number, number] | null; washed_plates?: number; plate_scoops?: number;
}
type Playmate = {
  state: string; round_id?: string | null; input_ready: boolean; preparation_ready?: boolean;
  skill_ready?: boolean;
  selected_skill?: string | null;
  holding_item: boolean; reason?: string | null; preparation?: Preparation | null;
  profile?: { name?: string; avatar?: string; profile_url?: string } | null;
}
type Installation = {
  status?: string; game_dir?: string; manifest_path?: string; framework?: string; framework_version?: string | null;
  plugin?: string; installed_version?: string | null; legacy?: boolean; framework_installed?: boolean;
  error?: string | null; detail?: string | null; backup_dir?: string;
}
type State = {
  address?: string; game_state?: string; connection_state?: string; desired?: boolean;
  session_id?: string; server_version?: string; retry_in?: number; last_error?: Problem | null;
  mode?: string; mode_supported?: boolean; pending_mode?: string | null;
  playmate_supported?: boolean; playmate_status?: Playmate | null; playmate_pending?: string | null;
  playmate_skills_supported?: boolean;
  playmate_auto_skill_supported?: boolean;
  playmate_profile_supported?: boolean; playmate_profile?: Profile;
  events_supported?: boolean; events_subscribed?: boolean; state_supported?: boolean; kitchen_supported?: boolean; mixing_supported?: boolean;
  kitchen_status_supported?: boolean;
  subscription_pending?: boolean; settings_pending?: boolean;
  installation?: Installation;
  settings?: { events_enabled: boolean; chatter_enabled: boolean; frequency: string }
    & Partial<Record<`${(typeof reminderCategories)[number]}_enabled`, boolean>>;
}

function profileLink(value?: string): string | undefined {
  if (!value || !/^https?:\/\//i.test(value)) return undefined
  try {
    const link = new URL(value)
    return link.username || link.password ? undefined : link.href
  } catch { return undefined }
}

const defaultProfile: Profile = { name: "N.E.K.O.", avatar: "", profile_url: "" }

function avatarSource(value?: string): string {
  return value && value.length <= 52000 && /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(value) ? value : avatar
}

async function makeAvatar(file: File): Promise<string> {
  if (file.size > 20 * 1024 * 1024) throw new Error("image too large")
  const data = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => typeof reader.result === "string" ? resolve(reader.result) : reject(new Error("image read failed"))
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })
  const image = document.createElement("img")
  await new Promise<void>((resolve, reject) => {
    image.onload = () => resolve()
    image.onerror = () => reject(new Error("invalid image"))
    image.src = data
  })
  const side = Math.min(image.naturalWidth, image.naturalHeight)
  if (!side) throw new Error("invalid image size")
  const canvas = document.createElement("canvas")
  for (const size of [96, 80, 64]) {
    canvas.width = canvas.height = size
    const ctx = canvas.getContext("2d")
    if (!ctx) throw new Error("image conversion unavailable")
    ctx.drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2, side, side, 0, 0, size, size)
    const png = canvas.toDataURL("image/png")
    if (png.length <= 52000) return png
  }
  throw new Error("image conversion too large")
}

const knownPhases = ["waiting_for_control", "waiting_for_kitchen", "waiting_for_feasible_order", "waiting_for_partner_supply",
  "waiting_for_skill_work",
  "clear_board_chop", "clear_board_item", "park_for_board", "park_board_item", "take_extinguisher", "extinguish_fire", "park_for_fire", "return_extinguisher", "rescue_ready_vessel", "waiting_for_oven_access", "yield_oven_access",
  "waiting_for_partner_delivery", "waiting_for_ingredients_or_processing", "waiting_for_supply", "awaiting_ingredient",
  "moving_to_receive", "receive_ingredient", "returning", "awaiting_return_window", "confirming_return", "deliver",
  "take_plate", "take_plate_to_collect", "take_plate_for_partner", "take_finished_plate", "recover_plate", "recover_plate_from_belt",
  "hand_off_plate", "hand_off_partial_plate", "hand_off_finished_plate", "wash_plates", "take_dirty_plates", "load_dirty_plates",
  "dock_platform", "dock_partner_platform", "board_platform", "stage_for_chopping", "stage_vessel", "empty_ruined_vessel",
  "switch_conveyor_supply", "deliver_partner_plate"]
const partnerActions = ["supply_ingredient", "throw_ingredient", "receive_ingredient", "pick_up_ingredient", "finish_order",
  "move_platform", "press_switch", "assemble_plate", "return_finished_plate", "leave_vessel", "yield_oven_access"]
const skills = ["prepare_ingredients", "serve_orders", "fill_in", "auto_cook"] as const
const skillLabel = (task: string) => `playmate.skill.${task}`
const ingredientNames = ["Rice", "SushiRice", "Pasta", "Meat", "BurritoMeat", "BurritoChicken", "Chicken", "Tomato", "PastaTomato",
  "Mushroom", "Lettuce", "Cucumber", "Cheese_Raw", "SushiFish", "Seaweed", "Egg", "Flour", "Tortilla", "ChoppedBun", "plate", "partial_plate", "completed_plate"]

const styles = `
.sous{--accent:#19866b;--soft:rgba(25,134,107,.09);max-width:850px;margin:auto;padding:6px 0 14px}
.sous *{box-sizing:border-box}.sous-header{display:flex;align-items:center;gap:14px;margin-bottom:20px}
.sous-mark{width:54px;height:54px;display:grid;place-items:center;border-radius:18px;background:var(--soft);color:var(--accent);font-size:28px}
.sous-eyebrow{font-size:10px;letter-spacing:.18em;color:var(--accent);font-weight:750;margin-bottom:6px}
.sous-title{font-size:26px;letter-spacing:-.03em;font-weight:750;margin:0}.sous-subtitle{opacity:.65;font-size:13px;line-height:1.6;margin:7px 0 0}
.sous-box{border:1px solid rgba(128,148,143,.22);border-radius:22px;overflow:hidden;background:rgba(128,148,143,.025)}
.sous-top{padding:15px 21px;background:linear-gradient(115deg,var(--soft),transparent);display:flex;align-items:center;justify-content:space-between;gap:12px}
.sous-top strong{font-size:15px}.sous-tag{font-size:10px;letter-spacing:.13em;opacity:.55}
.sous-connection-grid{display:grid;grid-template-columns:1fr 1.15fr;gap:0;border-top:1px solid rgba(128,148,143,.16)}
.sous-row{min-width:0;padding:16px 21px;display:flex;justify-content:space-between;align-items:center;gap:12px}.sous-row+.sous-row{border-left:1px solid rgba(128,148,143,.16)}
.sous-row>div{min-width:0;overflow-wrap:anywhere}.sous-connection-hint{padding:0 21px 13px;font-size:11px;opacity:.65;line-height:1.6}
.sous-install{padding:16px 21px;border-top:1px solid rgba(128,148,143,.16);display:grid;gap:11px}
.sous-install-path{display:flex;align-items:flex-end;gap:8px}.sous-install-path>label{flex:1;min-width:0}.sous-install-path button{flex:none}
.sous-install-status{display:flex;gap:10px;flex-wrap:wrap}.sous-install-status>div{flex:1 1 180px;display:flex;align-items:center;justify-content:space-between;gap:8px;border:1px solid rgba(128,148,143,.18);border-radius:10px;padding:9px 12px}
.sous-install-details summary{font-size:12px;cursor:pointer;opacity:.75}.sous-install-details label{display:block;margin-top:8px}.sous-install-message{font-size:12px;line-height:1.6;overflow-wrap:anywhere}
@media(max-width:550px){.sous-install{padding:15px 16px}.sous-install-path{align-items:stretch;flex-direction:column}.sous-install-status>div{flex-basis:100%}}
.sous-label{font-size:14px;font-weight:650}.sous-caption{font-size:12px;opacity:.55;margin-top:6px;line-height:1.5}
.sous-pill{border-radius:999px!important;padding:6px 12px!important;white-space:nowrap;font-size:12px!important;display:inline-flex;gap:7px;align-items:center}
.sous-buttons{display:flex;gap:9px;flex-shrink:0}
.sous-meta{margin:18px 4px 0;font-size:11px;opacity:.5;display:flex;gap:16px;flex-wrap:wrap;overflow-wrap:anywhere}
.sous-code{font-family:ui-monospace,monospace;font-size:12px}.sous-notice{margin:16px 0 0;border-radius:14px;padding:14px 17px;background:rgba(200,135,40,.09);font-size:12px;line-height:1.7}
.sous-dialog p{line-height:1.75}.sous-dialog small{display:block;opacity:.65;line-height:1.7}
.sous-modes{padding:15px 21px;border-top:1px solid rgba(128,148,143,.16)}
.sous-mode-options{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:14px}
.sous-mode-button{font:inherit;color:inherit;text-align:left;padding:14px;border:1px solid rgba(128,148,143,.25);border-radius:13px;background:transparent;cursor:pointer}
.sous-mode-button[aria-checked="true"]{border-color:var(--accent);background:var(--soft)}
.sous-mode-button:disabled{cursor:default;opacity:.55}.sous-mode-button:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.sous-mode-button strong{font-size:13px;display:block}.sous-mode-button span{display:block;font-size:11px;opacity:.65;line-height:1.6;margin-top:5px}
.sous-settings{padding:15px 21px;border-top:1px solid rgba(128,148,143,.16)}
.sous-settings-toggle{border:0;padding:3px 0;width:100%;color:inherit;background:none;display:flex;justify-content:space-between;align-items:center;text-align:left;font:inherit;cursor:pointer;gap:12px}.sous-settings-toggle:focus-visible{outline:2px solid var(--accent);outline-offset:4px}.sous-settings-toggle span:last-child{opacity:.65;font-size:12px}
.sous-setting-row{display:flex;align-items:center;justify-content:space-between;gap:20px;padding:18px 0}
.sous-setting-row+.sous-setting-row{border-top:1px solid rgba(128,148,143,.12)}
.sous-switch{border:0;padding:3px;width:42px;height:25px;border-radius:20px;flex-shrink:0;background:rgba(128,148,143,.4);cursor:pointer}
.sous-switch[aria-checked="true"]{background:var(--accent)}
.sous-switch span{display:block;width:19px;height:19px;background:white;border-radius:50%;transition:transform .15s}
.sous-switch[aria-checked="true"] span{transform:translateX(17px)}
.sous-switch:disabled{opacity:.45;cursor:default}.sous-switch:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.sous-frequency{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}
.sous-playmate{padding:16px 21px;border-top:1px solid rgba(128,148,143,.16);background:linear-gradient(120deg,rgba(49,119,157,.055),transparent)}
.sous-chef-card{display:flex;align-items:center;gap:14px;margin:14px 0 16px;padding:15px;border-radius:18px;border:1px solid rgba(60,137,170,.24);background:rgba(60,137,170,.07)}
.sous-avatar{width:56px;height:56px;border-radius:50%;flex:none;image-rendering:pixelated;background:rgba(54,111,144,.13);object-fit:cover}
.sous-avatar-edit{padding:0;border:0;background:none;cursor:pointer;flex:none;border-radius:50%;line-height:0}.sous-avatar-edit:focus-visible{outline:2px solid var(--accent);outline-offset:4px}
.sous-profile-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}
.sous-editor{display:flex;flex-direction:column;gap:15px}.sous-editor-avatar{display:flex;align-items:center;gap:15px;padding:12px;border-radius:14px;background:rgba(60,137,170,.08)}
.sous-editor-avatar .sous-avatar{width:76px;height:76px;image-rendering:auto}.sous-editor-input{display:block;width:100%;min-width:0;padding:10px 12px;margin-top:6px;border:1px solid rgba(128,148,143,.35);border-radius:10px;background:transparent;color:inherit;font:inherit;box-sizing:border-box}.sous-editor-input:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.sous-editor-error{font-size:12px;color:#b45309;line-height:1.5}.sous-editor-footer{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
/* A transform on the host Page creates a containing block for fixed dialogs. */
.neko-page.sous-page{animation-name:sous-page-fade-in}
@keyframes sous-page-fade-in{from{opacity:0}to{opacity:1}}
.sous-viewport-probe{position:fixed;inset:0;visibility:hidden;pointer-events:none}
.sous-viewport-modal.neko-modal-backdrop{inset:auto;top:var(--sous-visible-top,0px);left:var(--sous-visible-left,0px);width:var(--sous-visible-width,100vw);height:var(--sous-visible-height,100vh);display:flex;align-items:center;justify-content:center;padding:min(20px,4%)}
.sous-viewport-modal .neko-modal{max-height:100%;min-height:0;display:flex;flex-direction:column}
.sous-viewport-modal .neko-modal-header,.sous-viewport-modal .neko-modal-footer{flex:none}
.sous-viewport-modal .neko-modal-body{min-height:0;max-height:none;overflow:auto}
.sous-chef-info{flex:1;min-width:0}.sous-chef-name{display:block;font-size:17px;font-weight:750;overflow-wrap:anywhere}.sous-chef-name a{color:inherit;text-decoration:none}.sous-chef-name a:hover{text-decoration:underline}.sous-chef-sub{font-size:12px;opacity:.65;margin-top:4px}
.sous-play-actions{display:flex;flex-wrap:wrap;gap:9px;align-items:center}.sous-play-actions button{min-height:36px}
.sous-skill-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:12px 0}
.sous-skill-grid .sous-mode-button[aria-pressed="true"]{border-color:var(--accent);background:var(--soft)}
.sous-skill-option{display:flex;align-items:flex-start;gap:9px;min-width:0;cursor:pointer}
.sous-skill-option input{accent-color:var(--accent);margin:2px 0 0;flex:none}
.sous-skill-option:has(input:checked){border-color:var(--accent);background:var(--soft)}
.sous-skill-option:has(input:disabled){cursor:default;opacity:.55}
.sous-task-card{margin:16px 0 12px;padding:16px;border-radius:16px;background:rgba(128,148,143,.075);border:1px solid rgba(128,148,143,.18)}
.sous-task-head{display:flex;align-items:center;justify-content:space-between;gap:12px}.sous-task-head strong{font-size:14px;overflow-wrap:anywhere}
.sous-stage{font-size:14px;margin:10px 0 0;line-height:1.6;overflow-wrap:anywhere}.sous-task-tags{display:flex;flex-wrap:wrap;gap:7px;margin-top:11px}.sous-task-tag{font-size:11px;border:1px solid rgba(128,148,143,.22);padding:4px 8px;border-radius:8px;overflow-wrap:anywhere}
.sous-coop-callout{border-left:3px solid #4b91b5;background:rgba(60,137,170,.09);border-radius:8px;padding:10px 12px;margin:12px 0 0;font-size:13px;line-height:1.55;overflow-wrap:anywhere}
.sous-wait{font-size:12px;background:rgba(181,133,41,.1);padding:10px 12px;border-radius:10px;margin:12px 0;line-height:1.65}
.sous-reminder-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px;margin:12px 0 18px}
.sous-reminder-grid .sous-setting-row{padding:12px 13px;border:1px solid rgba(128,148,143,.18);border-radius:12px;align-items:center;gap:9px;min-width:0;background:rgba(128,148,143,.035)}
.sous-reminder-grid .sous-setting-row>div{min-width:0;overflow-wrap:anywhere}.sous-reminder-grid .sous-label{font-size:13px}.sous-reminder-grid .sous-caption{font-size:11px;margin-top:4px}
@media(max-width:550px){.sous-settings{padding:19px}.sous-frequency{grid-template-columns:1fr}.sous-setting-row{gap:12px}}
@media(max-width:550px){.sous-top,.sous-row,.sous-playmate,.sous-modes{padding:15px 16px}.sous-connection-grid{grid-template-columns:1fr}.sous-row+.sous-row{border-left:0;border-top:1px solid rgba(128,148,143,.12)}.sous-title{font-size:23px}.sous-row{gap:12px}.sous-code{font-size:11px}.sous-reminder-grid{grid-template-columns:1fr}.sous-chef-card{flex-wrap:wrap}.sous-play-actions button{flex:1 1 auto}}
`

export default function NekoSousPanel(props: PluginSurfaceProps<State>) {
  const { t } = props
  const state = props.state || {}
  const latest = useRef(props)
  latest.current = props
  const seen = useRef("")
  const working = useRef(false)
  const [busy, setBusy] = useState(false)
  const [gamePath, setGamePath] = useState(state.installation?.game_dir || "")
  const [manifestPath, setManifestPath] = useState(state.installation?.manifest_path || "")
  const [problem, setProblem] = useState<Problem | null>(null)
  const [settingsOpen, setSettingsOpen] = useState((state.mode || "companion") === "companion")
  const [editingProfile, setEditingProfile] = useState(false)
  const [viewportReady, setViewportReady] = useState(false)
  const [draft, setDraft] = useState<Profile>(defaultProfile)
  const [uploading, setUploading] = useState(false)
  const [profileError, setProfileError] = useState("")
  const fileInput = useRef<HTMLInputElement | null>(null)
  const viewportProbe = useRef<HTMLDivElement | null>(null)
  const uploadVersion = useRef(0)
  const connection = state.connection_state || "disconnected"
  const game = state.game_state || "unknown"
  const desired = !!state.desired
  const canConnect = props.actions.some(action => (action.entry_id || action.id) === "connect")
  const canDisconnect = props.actions.some(action => (action.entry_id || action.id) === "disconnect")
  const canSetMode = props.actions.some(action => (action.entry_id || action.id) === "set_mode")
  const canPlaymate = props.actions.some(action => (action.entry_id || action.id) === "playmate_action")
  const canEditProfile = props.actions.some(action => (action.entry_id || action.id) === "save_playmate_profile")
  const canDetectInstall = props.actions.some(action => (action.entry_id || action.id) === "detect_game_install")
  const canInstall = props.actions.some(action => (action.entry_id || action.id) === "install_game_plugin")
  const installation = state.installation || {}
  const installBusy = busy || installation.status === "checking" || installation.status === "installing"
  const sameGamePath = gamePath.trim() === (installation.game_dir || "")
  const installConflict = sameGamePath && (["conflict", "incomplete", "incompatible", "disabled"].includes(installation.framework || "") || installation.plugin === "conflict")
  const mode = state.mode || "companion"
  const modeDisabled = busy || !!state.pending_mode || connection !== "connected" || !state.mode_supported || !canSetMode
  const settings = state.settings || { events_enabled: true, chatter_enabled: true, frequency: "balanced" }
  const canSettings = props.actions.some(action => (action.entry_id || action.id) === "update_settings")
  const settingsBusy = busy || !!state.settings_pending || !!state.subscription_pending || !canSettings
  const subscriptionDisabled = settingsBusy || (desired && connection !== "connected")
    || (connection === "connected" && !state.events_supported)
  const chef = state.playmate_status || null
  const preparation = chef?.preparation || null
  const currentTask = preparation?.round_id === chef?.round_id ? preparation : null
  const runningTask = currentTask?.state === "running"
  const automaticSkill = !!state.playmate_auto_skill_supported
  const selectedSkill = chef?.selected_skill || null
  const skillWaiting = automaticSkill && !!selectedSkill && !runningTask
  const joined = chef?.state === "joined"
  const playmateBusy = busy || !!state.playmate_pending || !!state.pending_mode
  const playmateDisabled = playmateBusy || connection !== "connected" || mode !== "playmate" || !state.playmate_supported || !canPlaymate || !chef
  const savedProfile = state.playmate_profile || defaultProfile
  const shownProfile = joined && chef?.profile ? chef.profile : savedProfile
  const url = profileLink(shownProfile.profile_url)
  const profileChanged = joined && !!state.playmate_profile_supported && (shownProfile.name !== savedProfile.name
    || (shownProfile.avatar || "") !== savedProfile.avatar || (shownProfile.profile_url || "") !== savedProfile.profile_url)

  function openProfileEditor() {
    if (!canEditProfile) return
    uploadVersion.current += 1
    setDraft({ ...savedProfile })
    setUploading(false)
    setProfileError("")
    setEditingProfile(true)
  }

  function closeProfileEditor() {
    uploadVersion.current += 1
    setUploading(false)
    setEditingProfile(false)
  }

  async function selectAvatar(event: Event) {
    const input = event.target as HTMLInputElement
    const file = input.files?.[0]
    input.value = ""
    if (!file) return
    const version = ++uploadVersion.current
    setUploading(true)
    setProfileError("")
    try {
      const png = await makeAvatar(file)
      if (version === uploadVersion.current) setDraft(previous => ({ ...previous, avatar: png }))
    } catch {
      if (version === uploadVersion.current) setProfileError(t("profile.invalidImage"))
    } finally {
      if (version === uploadVersion.current) setUploading(false)
    }
  }

  async function saveProfile() {
    const name = draft.name.trim()
    const profile_url = draft.profile_url.trim()
    if (!name || name.length > 48 || (profile_url && !profileLink(profile_url))) {
      setProfileError(t("errors.invalid_playmate_profile"))
      return
    }
    if (await act("save_playmate_profile", { ...draft, name, profile_url })) closeProfileEditor()
  }

  function ingredientLabel(value: string) {
    if (value.startsWith("raw:")) value = value.slice(4)
    return ingredientNames.includes(value) ? t(`playmate.ingredientName.${value}`) : value
  }

  function phaseLabel(phase?: string | null) {
    if (!phase) return t("playmate.phase.waiting")
    if (knownPhases.includes(phase)) return t(`playmate.phase.${phase}`)
    for (const prefix of ["fetch_", "chop_", "scoop_", "add_", "hand_off_", "park_", "take_"]) {
      if (phase.startsWith(prefix)) return t(`playmate.phase.${prefix.slice(0, -1)}`, { item: ingredientLabel(phase.slice(prefix.length)) })
    }
    return t("playmate.phase.other", { phase })
  }

  function displayError(error: Problem) {
    if (seen.current === error.id) return
    seen.current = error.id
    setProblem(error)
  }

  function bridgeError(error: any, id: string): Problem {
    console.error("[NekoSous] Hosted UI request failed", { code: error?.code, message: error?.message })
    const code = error?.code === "PLUGIN_UI_ACTION_NOT_FOUND" ? "ui_action_missing"
      : error?.code === "PLUGIN_NOT_RUNNING" ? "plugin_not_running" : "ui_unavailable"
    return { id, code }
  }

  useEffect(() => {
    if (state.last_error) displayError(state.last_error)
  }, [state.last_error?.id])

  useEffect(() => { setSettingsOpen(mode === "companion") }, [mode])
  useEffect(() => { setGamePath(state.installation?.game_dir || "") }, [state.installation?.game_dir])
  useEffect(() => { setManifestPath(state.installation?.manifest_path || "") }, [state.installation?.manifest_path])

  const modalOpen = editingProfile || !!problem
  useEffect(() => {
    if (!modalOpen) {
      setViewportReady(false)
      return
    }
    const probe = viewportProbe.current
    const panel = probe?.parentElement
    if (!probe || !panel || typeof IntersectionObserver === "undefined") {
      setViewportReady(true)
      return
    }

    // The hosted iframe can be taller than its visible area. The intersection
    // rectangle includes clipping by the host, even in the sandboxed iframe.
    let ready = false
    const observer = new IntersectionObserver(([entry]) => {
      const { top, left, width, height } = entry.intersectionRect
      if (!width || !height) return
      panel.style.setProperty("--sous-visible-top", `${top}px`)
      panel.style.setProperty("--sous-visible-left", `${left}px`)
      panel.style.setProperty("--sous-visible-width", `${width}px`)
      panel.style.setProperty("--sous-visible-height", `${height}px`)
      // Wait for the first measurement before the modal focuses its controls.
      if (!ready) {
        ready = true
        setViewportReady(true)
      }
    })
    observer.observe(probe)
    // Parent scrolling may move the visible rectangle without changing its area.
    const timer = setInterval(() => {
      observer.unobserve(probe)
      observer.observe(probe)
    }, 100)
    return () => {
      clearInterval(timer)
      observer.disconnect()
      for (const side of ["top", "left", "width", "height"]) panel.style.removeProperty(`--sous-visible-${side}`)
    }
  }, [modalOpen])

  useEffect(() => {
    let active = true
    let refreshing = false
    const timer = setInterval(async () => {
      if (!active || refreshing) return
      refreshing = true
      try {
        await latest.current.api.refresh()
      } catch (error) {
        if (active && seen.current !== "context-unavailable") displayError(bridgeError(error, "context-unavailable"))
      } finally {
        refreshing = false
      }
    }, 2000)
    return () => { active = false; clearInterval(timer) }
  }, [])

  async function act(action: string, args: Record<string, any> = {}) {
    if (working.current) return false
    working.current = true
    setBusy(true)
    try {
      const installAction = action === "detect_game_install" || action === "install_game_plugin"
      const envelope = await props.api.call(action, args, { timeoutMs: action === "install_game_plugin" ? 120000 : action === "playmate_action" ? 30000 : 15000 })
      const result = envelope?.result || envelope?.data || envelope || {}
      if (!installAction && result.last_error) displayError(result.last_error)
      await props.api.refresh()
      return installAction ? result.installation?.status !== "error" : !result.last_error
    } catch (error) {
      displayError(bridgeError(error, `action-${Date.now()}`))
      return false
    } finally {
      working.current = false
      setBusy(false)
    }
  }

  const tone = connection === "connected" ? "success" : desired ? "warning" : "default"
  return <Page className="sous-page">
    <style>{styles}</style>
    <div className="sous">
      <div className="sous-header">
        <div className="sous-mark" aria-hidden="true">♨</div>
        <div>
          <div className="sous-eyebrow">{t("panel.eyebrow")}</div>
          <h1 className="sous-title">{t("panel.title")}</h1>
          <p className="sous-subtitle">{t("panel.subtitle")}</p>
        </div>
      </div>
      <div className="sous-box">
        <div className="sous-top"><strong>{t("panel.connection")}</strong><div className="sous-buttons">
          <Button tone={desired ? "default" : "primary"} disabled={busy || (desired ? !canDisconnect : !canConnect)} onClick={() => { void act(desired ? "disconnect" : "connect") }}>
            {t(busy ? "actions.working" : desired ? "actions.disconnect" : "actions.connect")}
          </Button>
        </div></div>
        <div className="sous-connection-grid">
        <div className="sous-row">
          <div><div className="sous-label">{t("panel.game")}</div><div className="sous-caption">{t("panel.gameName")}</div></div>
          <StatusBadge tone={game === "running" ? "success" : game === "unknown" ? "warning" : "default"} className="sous-pill">
            {t(`game.${game}`)}
          </StatusBadge>
        </div>
        <div className="sous-row">
          <div><div className="sous-label">{t("panel.server")}</div><div className="sous-caption sous-code">{state.address || "ws://127.0.0.1:48930/neko"}</div></div>
          <StatusBadge tone={tone} className="sous-pill">{t(`connection.${connection}`)}</StatusBadge>
        </div>
        </div>
        {connection !== "connected" && <div className="sous-connection-hint">{t(desired ? "panel.retryHint" : "panel.manualHint")}</div>}
        {canDetectInstall && canInstall && <section className="sous-install" aria-label={t("installer.title")}>
          <div className="sous-profile-heading"><strong className="sous-label">{t("installer.title")}</strong>
            <Button tone="primary" disabled={installBusy || game === "running" || installConflict}
              onClick={() => { void act("install_game_plugin", { game_dir: gamePath.trim(), manifest_path: manifestPath.trim() }) }}>
              {t(installation.status === "installing" ? "installer.installing" : sameGamePath && installation.framework === "missing" ? "installer.installWithFramework" : "installer.install")}
            </Button>
          </div>
          <div className="sous-install-path">
            <label className="sous-label">{t("installer.gameDir")}
              <input type="text" className="sous-editor-input sous-code" value={gamePath} placeholder={t("installer.gameDirPlaceholder")}
                disabled={installBusy} onInput={(event: Event) => setGamePath((event.target as HTMLInputElement).value)} />
            </label>
            <Button disabled={installBusy} onClick={() => { void act("detect_game_install", { game_dir: gamePath.trim() }) }}>
              {t(installation.status === "checking" ? "installer.checking" : gamePath.trim() ? "installer.detect" : "installer.autoDetect")}
            </Button>
          </div>
          <div className="sous-install-status">
            <div><span className="sous-label">BepInEx</span><StatusBadge tone={sameGamePath && installation.framework === "installed" ? "success" : "default"}>
              {t(`installer.framework.${sameGamePath ? installation.framework || "unknown" : "unknown"}`)}{sameGamePath && installation.framework_version ? ` ${installation.framework_version}` : ""}
            </StatusBadge></div>
            <div><span className="sous-label">NekoSous</span><StatusBadge tone={sameGamePath && installation.plugin === "installed" ? "success" : "default"}>
              {t(`installer.plugin.${sameGamePath ? installation.plugin || "unknown" : "unknown"}`)}{sameGamePath && installation.installed_version ? ` v${installation.installed_version}` : ""}
            </StatusBadge></div>
          </div>
          {sameGamePath && installation.legacy && <div className="sous-caption">{t("installer.legacyHint")}</div>}
          {game === "running" && <div className="sous-caption">{t("installer.closeGame")}</div>}
          {installConflict && <div className="sous-wait">{t("installer.conflictHint")}</div>}
          {installation.status === "success" && <div className="sous-install-message" role="status">{t(installation.framework_installed ? "installer.successWithFramework" : "installer.success")}</div>}
          {installation.error && <div className="sous-install-message sous-editor-error" role="alert">{t(`installer.error.${installation.error}`)}
            {installation.detail && <div className="sous-code">{installation.detail}</div>}</div>}
          <details className="sous-install-details" open={manifestPath ? true : undefined}>
            <summary>{t("installer.localSource")}</summary>
            <label className="sous-caption">{t("installer.manifestPath")}<input type="text" className="sous-editor-input sous-code"
              value={manifestPath} placeholder="install-manifest.json" disabled={installBusy}
              onInput={(event: Event) => setManifestPath((event.target as HTMLInputElement).value)} /></label>
          </details>
        </section>}
        <div className="sous-modes">
          <div className="sous-profile-heading"><div className="sous-label">{t("panel.mode")}</div>
            <Button disabled={!canEditProfile || busy} onClick={openProfileEditor}>{t("profile.edit")}</Button></div>
          <div className="sous-mode-options" role="radiogroup" aria-label={t("panel.mode")}>
            {["companion", "playmate"].map(value => <button type="button" role="radio"
              className="sous-mode-button" aria-checked={mode === value ? "true" : "false"} disabled={modeDisabled}
              onClick={() => { if (value !== mode) return act("set_mode", { mode: value }) }}>
              <strong>{t(`mode.${value}`)}</strong><span>{t(`mode.${value}Description`)}</span>
            </button>)}
          </div>
          <div className="sous-caption">{t(state.pending_mode ? "mode.pending" : connection !== "connected"
            ? "mode.connectFirst" : !state.mode_supported ? "mode.upgrade" : "mode.confirmed", { mode: t(`mode.${mode}`) })}</div>
        </div>
        {mode === "playmate" && <div className="sous-playmate">
          <div className="sous-label">{t("playmate.title")}</div>
          {connection === "connected" && !state.playmate_supported ? <div className="sous-wait">{t("playmate.upgrade")}</div> : <>
            <div className="sous-chef-card">
              <button type="button" className="sous-avatar-edit" aria-label={t("profile.edit")}
                disabled={!canEditProfile || busy} onClick={openProfileEditor}><img className="sous-avatar" src={avatarSource(shownProfile.avatar)} alt={t("playmate.avatar")} /></button>
              <div className="sous-chef-info">
                <div className="sous-chef-name">{url ? <a href={url} target="_blank" rel="noopener noreferrer">{shownProfile.name || "N.E.K.O."}</a> : (shownProfile.name || "N.E.K.O.")}</div>
                <div className="sous-chef-sub">{t("playmate.seat")}</div>
              </div>
              <StatusBadge tone={joined ? "success" : chef?.state === "failed" || chef?.state === "joining" ? "warning" : "default"} className="sous-pill">
                {t(`playmate.state.${chef?.state || "syncing"}`)}
              </StatusBadge>
            </div>
            {connection === "connected" && state.playmate_supported && !state.playmate_profile_supported && <div className="sous-caption">{t("profile.upgrade")}</div>}
            {profileChanged && <div className="sous-caption">{t("profile.nextJoin")}</div>}
            <div className="sous-play-actions">
              <Button tone="primary" disabled={playmateDisabled || (chef?.state !== "idle" && chef?.state !== "failed")}
                onClick={() => { void act("playmate_action", { action: "join" }) }}>{t("playmate.join")}</Button>
              <Button disabled={playmateDisabled || (!joined && chef?.state !== "joining")}
                onClick={() => { void act("playmate_action", { action: "leave" }) }}>{t("playmate.leave")}</Button>
            </div>
            {!joined && <div className="sous-caption">{t("playmate.joinHint")}</div>}
            {chef?.state === "failed" && chef.reason && <div className="sous-wait">{t("playmate.reason", { reason: chef.reason })}</div>}
            {(joined || automaticSkill) && <>
              <div className="sous-task-card">
                <div className="sous-task-head">
                  <strong>{t(automaticSkill && selectedSkill ? skillLabel(selectedSkill) : state.playmate_skills_supported && skills.some(skill => skill === preparation?.task) ? skillLabel(preparation!.task)
                    : preparation?.task === "auto_cook" ? "playmate.auto" : preparation?.task === "fulfill_order" ? "playmate.order" : "playmate.task")}</strong>
                  <StatusBadge tone={preparation?.state === "completed" ? "success" : preparation?.state === "blocked" ? "warning" : "default"} className="sous-pill">
                    {t(`playmate.taskState.${skillWaiting ? "waiting" : preparation?.state || "idle"}`)}
                  </StatusBadge>
                </div>
                {skillWaiting ? <div className="sous-caption">{t(!joined ? "playmate.skillWaitJoin" : chef?.round_id ? "playmate.skillWaitControl" : "playmate.skillWaitRound")}</div> : preparation ? <>
                  <div className="sous-stage">{preparation.state === "running" ? phaseLabel(preparation.phase) : t(`playmate.taskState.${preparation.state}`)}</div>
                  {preparation.reason && <div className="sous-caption">{t("playmate.reason", { reason: preparation.reason })}</div>}
                  <div className="sous-task-tags">
                    {preparation.order_id != null && <span className="sous-task-tag">{t("playmate.orderId", { id: preparation.order_id })}</span>}
                    {preparation.assignment && ["p2_solo", "p1_solo", "cooperate"].includes(preparation.assignment) && <span className="sous-task-tag">{t(`playmate.assignment.${preparation.assignment}`)}</span>}
                    {preparation.washed_plates != null && <span className="sous-task-tag">{t("playmate.washed", { count: preparation.washed_plates })}</span>}
                    {preparation.plate_scoops != null && <span className="sous-task-tag">{t("playmate.scoops", { count: preparation.plate_scoops })}</span>}
                    {!currentTask && <span className="sous-task-tag">{t("playmate.previousRound")}</span>}
                  </div>
                  {runningTask && preparation.partner_action && partnerActions.includes(preparation.partner_action) && <div className="sous-coop-callout">
                    <strong>{t("playmate.cooperation")}</strong><div>{t(`playmate.partner.${preparation.partner_action}`)}</div>
                    {preparation.partner_ingredient && <div className="sous-caption">{t("playmate.ingredient", { ingredient: ingredientLabel(preparation.partner_ingredient) })}</div>}
                    {preparation.partner_position && <div className="sous-caption sous-code">{t("playmate.target", { x: preparation.partner_position[0].toFixed(1), z: preparation.partner_position[2].toFixed(1) })}</div>}
                  </div>}
                </> : <div className="sous-caption">{t(automaticSkill ? "playmate.skillChoose" : chef?.round_id ? "playmate.readyHint" : "playmate.roundHint")}</div>}
              </div>
              {automaticSkill ? <div className="sous-skill-grid" role="radiogroup" aria-label={t("playmate.skills")}>
                {skills.map(skill => <label key={skill} className="sous-mode-button sous-skill-option">
                  <input type="radio" name="sous-playmate-skill" value={skill} checked={selectedSkill === skill}
                    disabled={playmateDisabled} onChange={(event: Event) => {
                      // The native control changed before the request was confirmed. Restore the server selection while waiting.
                      const group = (event.target as HTMLInputElement).closest(".sous-skill-grid")
                      group?.querySelectorAll<HTMLInputElement>('input[type="radio"]').forEach(option => { option.checked = option.value === selectedSkill })
                      if (selectedSkill !== skill) void act("playmate_action", { action: skill })
                    }} />
                  <div><strong>{t(skillLabel(skill))}</strong><span>{t(`${skillLabel(skill)}.hint`)}</span></div>
                </label>)}
              </div> : state.playmate_skills_supported && <div className="sous-skill-grid" role="group" aria-label={t("playmate.skills")}>
                {skills.map(skill => <button key={skill} type="button" className="sous-mode-button" aria-pressed={runningTask && preparation?.task === skill ? "true" : "false"}
                  disabled={playmateDisabled || !chef?.round_id || (!!runningTask && preparation?.task === skill)}
                  onClick={() => { void act("playmate_action", { action: skill }) }}>
                  <strong>{t(skillLabel(skill))}</strong><span>{t(`${skillLabel(skill)}.hint`)}</span>
                </button>)}
              </div>}
              <div className="sous-play-actions">
                {!state.playmate_skills_supported && <>
                <Button tone="primary" disabled={playmateDisabled || !chef?.round_id || runningTask}
                  onClick={() => { void act("playmate_action", { action: "auto_cook" }) }}>{t("playmate.auto")}</Button>
                <Button disabled={playmateDisabled || !chef?.round_id || runningTask}
                  onClick={() => { void act("playmate_action", { action: "fulfill_order" }) }}>{t("playmate.order")}</Button>
                </>}
                <Button disabled={playmateDisabled || (!runningTask && !selectedSkill)}
                  onClick={() => { void act("playmate_action", { action: "stop" }) }}>{t(automaticSkill ? "playmate.skillDisable" : "playmate.stop")}</Button>
              </div>
              <div className="sous-caption">{t(automaticSkill ? "playmate.skillAutoHint" : "playmate.focusHint")}</div>
              {!automaticSkill && chef?.round_id && !chef.input_ready && <div className="sous-wait">{t("playmate.focusWaiting")}</div>}
            </>}
            {state.playmate_pending && <div className="sous-caption">{t("playmate.pending")}</div>}
          </>}
        </div>}
        <div className="sous-settings">
          <button type="button" className="sous-settings-toggle" aria-expanded={settingsOpen ? "true" : "false"}
            onClick={() => setSettingsOpen(!settingsOpen)}><span className="sous-label">{t("settings.title")}</span>
            <span>{t(settingsOpen ? "settings.collapse" : "settings.expand")}</span></button>
          {settingsOpen && <>
          <div className="sous-setting-row">
            <div><div className="sous-label">{t("settings.events")}</div>
              <div className="sous-caption">{t("settings.eventsHint")}</div>
              <div className="sous-caption">{t(state.subscription_pending ? "settings.syncing"
                : connection !== "connected" ? "settings.offline" : !state.events_supported
                  ? "settings.upgradeEvents" : state.events_subscribed ? "settings.subscribed" : "settings.unsubscribed")}</div>
            </div>
            <button type="button" role="switch" aria-label={t("settings.events")} className="sous-switch"
              aria-checked={settings.events_enabled ? "true" : "false"} disabled={subscriptionDisabled}
              onClick={() => act("update_settings", { events_enabled: !settings.events_enabled })}><span /></button>
          </div>
          <div className="sous-label">{t("settings.categories")}</div>
          <div className="sous-reminder-grid">
          {reminderCategories.map(key => {
            const setting = `${key}_enabled` as const
            const enabled = settings[setting] !== false
            const unsupported = connection === "connected" && ((["fire", "ready", "overcooking"].includes(key) && !state.kitchen_supported)
              || (key.startsWith("mixing_") && !state.mixing_supported)
              || ((key === "plates" || key === "burned") && !state.kitchen_status_supported))
            return <div className="sous-setting-row" key={key}>
              <div><div className="sous-label">{t(`settings.${key}`)}</div>
                <div className="sous-caption">{t(`settings.${key}Hint`)}</div></div>
              <button type="button" role="switch" aria-label={t(`settings.${key}`)} className="sous-switch"
                aria-checked={enabled ? "true" : "false"} disabled={settingsBusy || !settings.events_enabled || unsupported}
                onClick={() => act("update_settings", { [setting]: !enabled })}><span /></button>
            </div>
          })}
          </div>
          {connection === "connected" && !state.kitchen_supported && <div className="sous-caption">{t("settings.upgradeKitchen")}</div>}
          {connection === "connected" && !state.mixing_supported && <div className="sous-caption">{t("settings.upgradeMixing")}</div>}
          {connection === "connected" && !state.kitchen_status_supported && <div className="sous-caption">{t("settings.upgradeKitchenStatus")}</div>}
          <div className="sous-label">{t("settings.conversation")}</div>
          <div className="sous-setting-row">
            <div><div className="sous-label">{t("settings.chatter")}</div><div className="sous-caption">{t("settings.chatterHint")}</div></div>
            <button type="button" role="switch" aria-label={t("settings.chatter")} className="sous-switch"
              aria-checked={settings.chatter_enabled ? "true" : "false"} disabled={settingsBusy || !settings.events_enabled}
              onClick={() => act("update_settings", { chatter_enabled: !settings.chatter_enabled })}><span /></button>
          </div>
          <div className="sous-label">{t("settings.frequency")}</div>
          <div className="sous-frequency" role="radiogroup" aria-label={t("settings.frequency")}>
            {["quiet", "balanced", "lively"].map(value => <button type="button" role="radio"
              className="sous-mode-button" aria-checked={settings.frequency === value ? "true" : "false"}
              disabled={settingsBusy || !settings.events_enabled || !settings.chatter_enabled}
              onClick={() => { if (value !== settings.frequency) return act("update_settings", { frequency: value }) }}>
              <strong>{t(`frequency.${value}`)}</strong><span>{t(`frequency.${value}Hint`)}</span>
            </button>)}
          </div>
          <div className="sous-caption">{t("settings.pacingHint")}</div>
          {connection === "connected" && settings.events_enabled && !state.state_supported
            && <div className="sous-caption">{t("settings.upgradeState")}</div>}
          </>}
        </div>
      </div>
      {!canConnect && <div className="sous-notice">{t("panel.startPlugin")}</div>}
      {state.last_error && <div className="sous-notice">{t(`errors.${state.last_error.code}`)} {t("errors.logs")}</div>}
      <div className="sous-meta">
        <span>{t("panel.refreshHint")}</span>
        {state.server_version && <span>{t("panel.version", { version: state.server_version })}</span>}
        {state.session_id && <span>{t("panel.session", { id: state.session_id.slice(0, 8) })}</span>}
      </div>
      {modalOpen && <div className="sous-viewport-probe" ref={viewportProbe} aria-hidden="true" />}
      <Modal className="sous-viewport-modal" open={editingProfile && viewportReady} title={t("profile.edit")} onClose={closeProfileEditor} footer={<div className="sous-editor-footer">
        <Button disabled={busy} onClick={closeProfileEditor}>{t("profile.cancel")}</Button>
        <Button tone="primary" disabled={busy || uploading || !canEditProfile} onClick={saveProfile}>{t("actions.saveProfile")}</Button>
      </div>}>
        <div className="sous-editor">
          <div className="sous-editor-avatar">
            <button type="button" className="sous-avatar-edit" aria-label={t("profile.upload")} disabled={uploading || busy}
              onClick={() => fileInput.current?.click()}><img className="sous-avatar" src={avatarSource(draft.avatar)} alt={t("playmate.avatar")} /></button>
            <div><div className="sous-label">{t(uploading ? "profile.processing" : "profile.upload")}</div>
              <div className="sous-caption">{t("profile.imageHint")}</div>
              {draft.avatar && <Button disabled={uploading || busy} onClick={() => { setDraft(previous => ({ ...previous, avatar: "" })) }}>{t("profile.resetAvatar")}</Button>}
            </div>
            <input ref={fileInput} type="file" accept="image/*" aria-label={t("profile.upload")} style={{ display: "none" }} onChange={selectAvatar} />
          </div>
          <label className="sous-label">{t("profile.name")}<input className="sous-editor-input" type="text" maxLength={48}
            value={draft.name} disabled={busy} onInput={(event: Event) => setDraft(previous => ({ ...previous, name: (event.target as HTMLInputElement).value }))} /></label>
          <label className="sous-label">{t("profile.url")}<input className="sous-editor-input" type="url" maxLength={512} placeholder="https://"
            value={draft.profile_url} disabled={busy} onInput={(event: Event) => setDraft(previous => ({ ...previous, profile_url: (event.target as HTMLInputElement).value }))} /></label>
          <div className="sous-caption">{t("profile.saveHint")}</div>
          {profileError && <div className="sous-editor-error" role="alert">{profileError}</div>}
        </div>
      </Modal>
      <Modal className="sous-viewport-modal" open={!!problem && viewportReady} title={t(problem?.code === "game_not_running" ? "errors.gameTitle" : problem?.code.startsWith("playmate_") ? "playmate.errorTitle" : "errors.title")}
        onClose={() => { setProblem(null) }} footer={<Button tone="primary" onClick={() => { setProblem(null) }}>{t("actions.ok")}</Button>}>
        <div className="sous-dialog"><p>{problem ? t(`errors.${problem.code}`) : ""}</p>
          {problem?.code.startsWith("playmate_") && problem?.detail && <small>{problem.detail}</small>}<small>{t("errors.logs")}</small></div>
      </Modal>
    </div>
  </Page>
}
