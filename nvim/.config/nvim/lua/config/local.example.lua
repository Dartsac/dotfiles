-- An example of lua/config/local.lua, this machine's own values for this
-- Neovim config. Copy it to local.lua (git ignores that file) and uncomment
-- what you need. init.lua loads it last, so it can also change the options of
-- lua/config/options.lua and the keys of lua/config/keymaps.lua. Options set
-- for a filetype, and other keys, are set later: see the end.

-- After lazy.nvim installs or updates plugins, commit lazy-lock.json by itself
-- in the clone this config is stowed from (not pushed). Off without this.
-- vim.g.commit_lazy_lockfile = true

-- An Obsidian vault: its notes get obsidian.nvim (instead of Marksman), and
-- <leader>dn and <leader>dg search it. No vault without this.
-- vim.g.obsidian_vault = "~/Documents/vault"

-- The Python that Python plugins use, with pynvim installed (otherwise
-- python3 from PATH).
-- vim.g.python3_host_prog = vim.fn.expand("~/.venvs/nvim/bin/python3")

-- PlantUML preview: Java and the PlantUML jar (otherwise `java` from PATH and
-- the jar bundled with plantuml-previewer.vim).
-- vim.g["plantuml_previewer#java_path"] = "/opt/homebrew/opt/openjdk/bin/java"
-- vim.g["plantuml_previewer#plantuml_jar_path"] = vim.fn.expand("~/tools/plantuml/plantuml.jar")

-- Some options are set again for each file of a filetype: wrap and spell in
-- lua/config/autocommands.lua, others in after/ftplugin. Change one there with
-- an autocommand of your own, which runs after those.
-- vim.api.nvim_create_autocmd("FileType", {
-- 	pattern = "markdown",
-- 	command = "setlocal nowrap",
-- })

-- The keys of lua/plugins/whichkey.lua are set once Neovim has started, and
-- those in another plugin's `keys` again when that plugin loads. Change them
-- after both: load the plugin, then set the key.
-- vim.api.nvim_create_autocmd("User", {
-- 	pattern = "VeryLazy",
-- 	once = true,
-- 	callback = vim.schedule_wrap(function()
-- 		vim.keymap.set("n", "<leader>w", "<cmd>wall<cr>", { desc = "Save All" })
-- 		require("lazy").load({ plugins = { "telescope.nvim" } })
-- 		vim.keymap.set("n", "<C-f>", "<cmd>Telescope git_files<cr>", { desc = "Git Files" })
-- 	end),
-- })
