-- Core Telescope plug-in

local function harpoon_index(filepath)
	local ok, harpoon = pcall(require, "harpoon")
	if not ok then
		return nil
	end
	local rel = vim.fn.fnamemodify(filepath, ":.")
	-- pairs: a line left blank in the quick menu is a gap.
	for i, item in pairs(harpoon:list().items) do
		if item.value == rel then
			return i
		end
	end
end

local function make_harpoon_entry(opts)
	local entry_display = require("telescope.pickers.entry_display")
	local make_entry = require("telescope.make_entry")
	local displayer = entry_display.create({
		separator = " ",
		items = { { width = 4 }, { remaining = true } },
	})
	local original = make_entry.gen_from_file(opts)
	return function(line)
		local entry = original(line)
		if not entry then
			return
		end
		entry.display = function(e)
			local index = harpoon_index(e.path)
			return displayer({
				{ index and ("󱡀 " .. index) or "    ", index and "WhichKeyIconBlue" or nil },
				e.value,
			})
		end
		return entry
	end
end

return {
	"nvim-telescope/telescope.nvim",
	branch = "master",
	cmd = "Telescope",
	keys = {
		{
			"<C-f>",
			function()
				require("telescope.builtin").find_files({
					cwd = vim.fn.getcwd(),
					entry_maker = make_harpoon_entry({}),
				})
			end,
			desc = "Find files in CWD",
		},
		{
			"<leader>fa",
			function()
				require("telescope.builtin").find_files({
					cwd = vim.fn.getcwd(),
					no_ignore = true,
					entry_maker = make_harpoon_entry({}),
				})
			end,
			desc = "Find files, also ignored (not node_modules or .git)",
		},
		{
			"<leader>fh",
			function()
				require("telescope.builtin").help_tags()
			end,
			desc = "Help tags",
		},
		{
			"<C-S-f>",
			function()
				require("config.telescope.multigrep")()
			end,
			desc = "Multi grep",
		},
		{
			"<leader>mf",
			function()
				require("config.telescope.multigrep_filesonly")()
			end,
			desc = "Multi grep (files only)",
		},
		{
			"<leader>mg",
			function()
				require("config.telescope.multigrep")()
			end,
			desc = "Multi grep (locations)",
		},
	},
	dependencies = {
		{ "nvim-lua/plenary.nvim" },
	},
	config = function()
		local ok, telescope = pcall(require, "telescope")
		if not ok then
			return
		end

		local actions = require("telescope.actions")
		local action_state = require("telescope.actions.state")

		telescope.setup({
			pickers = {
				find_files = { hidden = true },
			},
			defaults = {
				file_ignore_patterns = { "node_modules", "%.git/" },
				-- <leader>sl resumes the most recent picker. Keep the cache bounded
				-- (Telescope's defaults, stated explicitly): one picker, 1000 entries.
				cache_picker = { num_pickers = 1, limit_entries = 1000 },
				selection_strategy = "reset",
				sorting_strategy = "ascending",
				layout_config = {
					horizontal = { prompt_position = "top" },
				},
				mappings = {
					i = {
						["<C-j>"] = actions.move_selection_next,
						["<C-k>"] = actions.move_selection_previous,
						["<Tab>"] = actions.move_selection_worse,
						["<S-Tab>"] = actions.move_selection_better,
						["<esc>"] = actions.close,
						["<CR>"] = actions.select_default,
						["<C-h>"] = function(prompt_bufnr)
							local entry = action_state.get_selected_entry()
							if not entry then
								return
							end
							local filepath = entry.path or entry.filename
							if not filepath then
								return
							end
							local rel = vim.fn.fnamemodify(filepath, ":.")
							local harpoon = require("harpoon")
							local list = harpoon:list()
							local index = harpoon_index(filepath)
							if index then
								-- Not list:remove_at(), which leaves a gap in the list.
								require("config.harpoon_cleanup").remove(
									harpoon,
									{ { list = list, item = list.items[index] } }
								)
							else
								list:add({ value = rel, context = { row = 1, col = 0 } })
							end
							local picker = action_state.get_current_picker(prompt_bufnr)
							picker:refresh(picker.finder, { reset_prompt = false })
						end,
					},
				},
			},
		})
	end,
}
