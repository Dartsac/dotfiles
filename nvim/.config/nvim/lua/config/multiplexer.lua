-- Splits, project sessions and window/pane navigation for the multiplexer that
-- applies here, chosen as fish's functions/multiplexer.fish chooses it: the
-- pane's own (tmux via $TMUX, herdr via $HERDR_ENV), otherwise the Default
-- multiplexer ($DEFAULT_MULTIPLEXER) when installed, else tmux, else herdr.
-- External processes are started with argument lists; the only shell strings
-- are the fixed /bin/sh script and the fish-quoted pane input below, so paths
-- stay literal.
local M = {}

local function adapted(args)
	-- Route pane commands through clarity's adapter when available. It is a
	-- transparent pass-through for windows not using always-framed mode.
	local adapter = vim.fn.expand("~/.config/tmux/plugins/tmux-pane-clarity/bin/tmux")
	if args[1] == "tmux" and vim.fn.executable(adapter) == 1 then
		args = vim.deepcopy(args)
		args[1] = adapter
	end
	return args
end

local function in_tmux()
	return vim.env.TMUX ~= nil and vim.env.TMUX ~= ""
end

-- herdr removes TMUX from its panes, while a tmux started in one passes that
-- pane's HERDR_ENV on to its own: with both set, the pane is tmux's.
local function in_herdr()
	return vim.env.HERDR_ENV == "1" and not in_tmux()
end

--- "herdr" or "tmux": the multiplexer that applies here.
function M.current()
	if in_herdr() then
		return "herdr"
	elseif in_tmux() then
		return "tmux"
	end
	local by_preference = vim.env.DEFAULT_MULTIPLEXER == "herdr" and { "herdr", "tmux" } or { "tmux", "herdr" }
	for _, name in ipairs(by_preference) do
		if vim.fn.executable(name) == 1 then
			return name
		end
	end
	-- Neither is installed: create_session says tmux is missing.
	return "tmux"
end

local function herdr_bin()
	-- A running server can keep a stale binary path after an update. Same rule
	-- as herdr's scripts/herdr-bin.sh and herdr_cli.py: only an executable
	-- regular file counts (executable() rejects directories), else PATH.
	local configured = vim.env.HERDR_BIN_PATH
	if configured and configured ~= "" and vim.fn.executable(configured) == 1 then
		return configured
	end
	return "herdr"
end

local function report(result, fallback)
	vim.notify(vim.trim(result.stderr or "") ~= "" and result.stderr or fallback, vim.log.levels.ERROR)
end

-- Start a process, reporting a failure to start; on_exit makes it asynchronous.
local function spawn(args, on_exit)
	local ok, process = pcall(vim.system, args, { text = true }, on_exit)
	if not ok then
		vim.notify(tostring(process), vim.log.levels.ERROR)
		return nil
	end
	return process
end

local function run(args)
	local process = spawn(adapted(args))
	return process and process:wait()
end

local function checked(args)
	local result = run(args)
	if not result then
		return nil
	end
	if result.code ~= 0 then
		report(result, args[1] .. " command failed")
		return nil
	end
	return result
end

-- The text for a tmux argument that tmux expands as a format, in which #S is
-- replaced and #(command) runs: each # doubled, except before a [, where tmux
-- keeps every # as it is.
local function tmux_literal(text)
	return (text:gsub("(#+)(%[?)", function(hashes, bracket)
		return (bracket == "" and hashes:rep(2) or hashes) .. bracket
	end))
end

local function nvim_args(filepath)
	-- Use a fixed POSIX script with literal arguments, regardless of Neovim's
	-- 'shell' or tmux's default-shell. Leave a shell open after Neovim exits.
	return { "/bin/sh", "-c", '"$1" -- "$2"; exec "$SHELL"', "nvim-tmux", vim.v.progpath, filepath }
end

-- herdr panes start their own shell (fish, per herdr's config.toml), so the
-- editor command is typed into it: quote each word for fish.
local function fish_quote(word)
	return "'" .. word:gsub("\\", "\\\\"):gsub("'", "\\'") .. "'"
end

local function nvim_command(filepath)
	return fish_quote(vim.v.progpath) .. " -- " .. fish_quote(filepath)
end

local function run_in_herdr_pane(pane, command)
	return checked({ herdr_bin(), "pane", "run", pane, command }) ~= nil
end

local function json_field(result, ...)
	local ok, response = pcall(vim.json.decode, result.stdout or "", { luanil = { object = true } })
	return ok and type(response) == "table" and vim.tbl_get(response, ...) or nil
end

-- Run args and return the JSON field at the given keys (plus the result),
-- reporting a failed command or a missing field as `<what> returned no …`.
local function checked_field(args, what, ...)
	local result = checked(args)
	if not result then
		return nil
	end
	local value = json_field(result, ...)
	if not value then
		vim.notify(what .. " returned no " .. select(select("#", ...), ...):gsub("_", " "), vim.log.levels.ERROR)
	end
	return value, result
end

local function herdr_split(filepath, direction)
	local pane = checked_field({
		herdr_bin(),
		"pane",
		"split",
		"--current",
		"--direction",
		direction == "horizontal" and "down" or "right",
		"--cwd",
		vim.fn.getcwd(),
		"--focus",
	}, "herdr pane split", "result", "pane", "pane_id")
	return pane ~= nil and run_in_herdr_pane(pane, nvim_command(filepath))
end

--- Open filepath in Neovim in a new pane: "vertical" splits side by side
--- (tmux -h, herdr right), "horizontal" stacks it below.
function M.split(filepath, direction)
	if in_herdr() then
		return herdr_split(filepath, direction)
	end
	if not in_tmux() then
		vim.notify("Open Neovim inside tmux or herdr before creating a split", vim.log.levels.WARN)
		return false
	end
	-- tmux executes multiple command arguments directly. Pass paths as positional
	-- arguments so /bin/sh never parses quoting intended for Neovim's 'shell'.
	return checked(vim.list_extend({
		"tmux",
		"split-window",
		direction == "horizontal" and "-v" or "-h",
		"-c",
		tmux_literal(vim.fn.getcwd()),
	}, nvim_args(filepath))) ~= nil
end

local function editable_file()
	local current_file = vim.fn.expand("%:p")
	if current_file ~= "" and vim.bo.buftype == "" then
		return current_file
	end
end

local function create_herdr_workspace()
	-- The project picker owns workspace matching (project_path metadata), so
	-- Ctrl-f and this command find each other's workspaces.
	local cwd = vim.fn.getcwd()
	local args = { "python3", vim.fn.expand("~/.config/herdr/scripts/project-picker.py"), "--json" }
	if not in_herdr() then
		table.insert(args, "--default-session")
	end
	table.insert(args, cwd)
	local workspace, result = checked_field(args, "The herdr project picker", "workspace_id")
	if not workspace then
		return
	end
	local file = editable_file()
	if file then
		-- A new workspace's first pane gets the editor; an existing workspace
		-- gets it in a new tab.
		local pane = json_field(result, "root_pane_id")
			or checked_field(
				{ herdr_bin(), "tab", "create", "--workspace", workspace, "--cwd", cwd, "--focus" },
				"herdr tab create",
				"result",
				"root_pane",
				"pane_id"
			)
		if not pane or not run_in_herdr_pane(pane, nvim_command(file)) then
			return
		end
	end
	if not in_herdr() then
		vim.notify("Workspace ready. Attach from a shell with: herdr")
	end
end

-- The name of the folder's tmux session, and whether it runs: named and found
-- as the tmux package's scripts/sessionizer.py and fish's functions/dev.fish
-- do, so each finds the others' sessions. . and : become _, as tmux reads them
-- in a target as a pane and a window, and where another folder's session has
-- the name, the folders above are added: two/web. nil when tmux does not start.
local function tmux_session(folder)
	local function named(path)
		return (path:gsub("[.:]", "_"))
	end
	local function real(path)
		return vim.uv.fs_realpath(path) or path
	end
	-- -u: a name or path is not ASCII alone, whatever the locale says.
	local listing = run({ "tmux", "-u", "list-sessions", "-F", "#{session_name}:#{session_path}" })
	if not listing then
		return nil
	end
	local folders = {} -- empty without a server
	for name, path in (listing.stdout or ""):gmatch("([^:\n]+):([^\n]*)") do
		folders[name] = path
	end
	local parts = vim.split(named(folder):gsub("^/", ""), "/")
	local name, free
	for start = #parts, 1, -1 do
		name = table.concat(parts, "/", start)
		name = name ~= "" and name or "project"
		local path = folders[name]
		if not path then
			free = free or name
		else
			-- A restored session starts where its first pane was, below its
			-- folder or elsewhere, and one made by hand anywhere. Its folder is
			-- the nearest of that name at or above its start; with none there,
			-- it is taken for the folder asked about.
			local at = (named(path) .. "/"):match("^.*()/" .. vim.pesc(name) .. "/")
			if not at or real(path:sub(1, at + #name)) == real(folder) then
				return name, true
			end
		end
	end
	return free or name, false
end

function M.create_session()
	if M.current() == "herdr" then
		return create_herdr_workspace()
	end
	if vim.fn.executable("tmux") == 0 then
		vim.notify("tmux is not installed", vim.log.levels.ERROR)
		return
	end

	local cwd = vim.fn.getcwd()
	local session_name, exists = tmux_session(cwd)
	if not session_name then
		return
	end

	if not exists then
		local args = { "tmux", "new-session", "-d", "-s", tmux_literal(session_name), "-c", tmux_literal(cwd) }
		local current_file = editable_file()
		if current_file then
			-- Start the editor directly instead of typing into an unknown shell.
			vim.list_extend(args, nvim_args(current_file))
		end
		if not checked(args) then
			return
		end
	end

	if in_tmux() then
		checked({ "tmux", "switch-client", "-t", "=" .. session_name })
	else
		-- Do not quit the editor or write a shared shell-wrapper marker. Modified
		-- buffers remain here; another Neovim process only sees files saved to disk.
		-- Quoted for fish and for a POSIX shell: in both, a ' or \ stands outside
		-- the quotes, after a \. The name may hold parts of the folder's path.
		local quoted = "'=" .. session_name:gsub("[\\']", "'\\%0'") .. "'"
		vim.notify("Session ready. Attach from a shell with: tmux attach-session -t " .. quoted)
	end
end

-- Window/pane navigation (formerly vim-tmux-navigator). Move between Neovim
-- windows; at the edge, hand over to the multiplexer. It is started directly
-- and not waited for: vim-tmux-navigator went through system(), which starts
-- Neovim's 'shell' (fish, with its whole config) on every move.
local TMUX_FLAG = { h = "-L", j = "-D", k = "-U", l = "-R", p = "-l" }
local HERDR_DIRECTION = { h = "left", j = "down", k = "up", l = "right" }
local last_was_tmux = false

local function start(args, failure)
	return spawn(args, function(result)
		if result.code ~= 0 then
			vim.schedule(function()
				report(result, failure)
			end)
		end
	end)
end

-- Move to the window `direction` (h/j/k/l) leads to; false at Neovim's edge.
-- A window floating over another (the Snacks explorer's list over its
-- sidebar split) looks from the window under it: from a float, wincmd lands
-- on that window, as if a move had happened. nvim_win_call looks without
-- entering it.
local function move_inside(direction)
	local window = vim.api.nvim_get_current_win()
	local float = vim.api.nvim_win_get_config(window)
	local from = window
	if float.relative == "win" and float.win and vim.api.nvim_win_is_valid(float.win) then
		from = float.win
	end
	local target = vim.api.nvim_win_call(from, function()
		return vim.fn.win_getid(vim.fn.winnr(direction))
	end)
	if target == 0 or target == from or target == window then
		return false
	end
	return pcall(vim.api.nvim_set_current_win, target)
end

function M.navigate(direction)
	local window = vim.api.nvim_get_current_win()
	if in_herdr() then
		local herdr_direction = HERDR_DIRECTION[direction]
		if not herdr_direction then
			-- herdr has no "previous pane", so <C-\> stays inside Neovim.
			pcall(vim.cmd.wincmd, direction)
			return nil
		end
		if move_inside(direction) then
			return nil
		end
		local pane = vim.env.HERDR_PANE_ID
		if not pane or pane == "" then
			vim.notify("Cannot navigate herdr panes: HERDR_PANE_ID is missing", vim.log.levels.ERROR)
			return nil
		end
		-- Anchor the asynchronous move to this editor, not global client focus.
		return start(
			{ herdr_bin(), "pane", "focus", "--direction", herdr_direction, "--pane", pane },
			"herdr pane focus failed"
		)
	end

	local pane = in_tmux() and vim.env.TMUX_PANE
	-- Like vim-tmux-navigator: "previous" returns to tmux's last pane if the
	-- previous move left tmux, otherwise to Neovim's previous window.
	local to_last_tmux_pane = direction == "p" and last_was_tmux
	local at_edge
	if direction == "p" then
		if not to_last_tmux_pane then
			pcall(vim.cmd.wincmd, direction)
		end
		at_edge = vim.api.nvim_get_current_win() == window
	else
		at_edge = not move_inside(direction)
	end
	if not pane or not (to_last_tmux_pane or at_edge) then
		last_was_tmux = false
		return nil
	end
	last_was_tmux = true
	return start(adapted({ "tmux", "select-pane", "-t", pane, TMUX_FLAG[direction] }), "tmux select-pane failed")
end

return M
