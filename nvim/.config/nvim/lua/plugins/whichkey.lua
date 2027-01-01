-- lua/plugins/whichkey.lua
return {
	{
		"folke/which-key.nvim",
		event = "VeryLazy",
		config = function()
			local wk = require("which-key")
			-- Keep the built-in popup and count handling, but replace its adapter
			-- so the selected label is the exact text inserted into the buffer.
			require("which-key.plugins.spelling").expand = require("config.spelling").expand

			wk.setup({
				preset = "helix",
				plugins = {
					marks = true,
					registers = true,
					spelling = { enabled = true }, -- 10 suggestions: config/spelling.lua
					presets = {
						operators = false,
						motions = false,
						text_objects = false,
						windows = false,
						nav = false,
						z = false,
						g = false,
					},
				},
				win = {
					border = "rounded",
					no_overlap = false,
					padding = { 1, 2 },
					title = false,
					title_pos = "center",
					zindex = 1000,
				},
				icons = { mappings = true, colors = true },
				show_help = false,
				show_keys = false,
				disable = { buftypes = {}, filetypes = { "TelescopePrompt" } },
				filter = function(mapping)
					return mapping.desc and mapping.desc ~= ""
				end,
			})

			wk.add({
				-- Describe native spelling commands without replacing their behavior.
				{ "zg", desc = "Add Word to Personal Dictionary", mode = "n" },
				{ "zug", desc = "Undo Adding Word to Personal Dictionary", mode = "n" },
				-- Dynamically add harpooned files using the expand function
				{
					"<leader>",
					group = "Harpoon",
					expand = function()
						local ok, harpoon = pcall(require, "harpoon")
						if not ok then
							return {}
						end

						local ret = {}
						local list = harpoon:list()
						for i = 1, list:length() do
							local mark = list.items[i] -- nil for a line left blank in the quick menu
							if mark then
								ret[#ret + 1] = {
									tostring(i),
									function()
										harpoon:list():select(i)
									end,
									desc = mark.value,
									icon = { icon = "󱡀", hl = "WhichKeyIconBlue" },
									hidden = #ret > 0 or nil, -- the popup lists the first entry only
								}
							end
						end
						return ret
					end,
				},
				-- General mappings
				{
					"<leader>b",
					function()
						local actions = require("telescope.actions")
						require("telescope.builtin").buffers(require("telescope.themes").get_dropdown({
							previewer = false,
							-- Close the highlighted buffer: Ctrl-d in insert mode, dd in normal mode
							attach_mappings = function(_, map)
								map("i", "<C-d>", actions.delete_buffer)
								map("n", "dd", actions.delete_buffer)
								return true
							end,
						}))
					end,
					desc = "Buffers",
					mode = "n",
				},
				{ "<leader>n", "<cmd>nohlsearch<CR>", desc = "No Highlight", mode = "n" },
				{ "<leader>q", "<cmd>confirm q<CR>", desc = "Quit", mode = "n" },
				{ "<leader>w", "<cmd>w<CR>", desc = "Save", mode = "n" },
				{ "<leader>m", "<cmd>messages<CR>", desc = "Messages", mode = { "n", "v" } },

				-- Lazy
				{ "<leader>L", "<cmd>Lazy<cr>", desc = "Lazy", mode = "n" },

				-- LSP Group
				{ "<leader>l", group = "LSP" },
				{ "<leader>M", "<cmd>Mason<cr>", desc = "Mason", mode = "n" },
				{
					"<leader>lS",
					"<cmd>Telescope lsp_dynamic_workspace_symbols<cr>",
					desc = "Workspace Symbols",
					mode = "n",
				},
				{
					"<leader>la",
					"<cmd>lua vim.lsp.buf.code_action()<cr>",
					desc = "Code Action (fixes the server offers)",
					mode = "n",
				},
				{
					"<leader>ld",
					"<cmd>Telescope diagnostics bufnr=0<cr>",
					desc = "Document Diagnostics",
					mode = "n",
				},
				{
					"<leader>lf",
					function()
						require("lsp.handlers").format({ async = true })
					end,
					desc = "Format (null-ls preferred)",
					mode = "n",
				},
				{
					"<leader>li",
					function()
						require("config.tooling").show_report()
					end,
					desc = "Info (clients, formatter route)",
					mode = "n",
				},
				{
					"<leader>lj",
					function()
						vim.diagnostic.jump({ count = 1, float = true })
					end,
					desc = "Next Diagnostic",
					mode = "n",
				},
				{
					"<leader>lk",
					function()
						vim.diagnostic.jump({ count = -1, float = true })
					end,
					desc = "Prev Diagnostic",
					mode = "n",
				},
				{
					"<leader>ll",
					"<cmd>lua vim.lsp.codelens.run()<cr>",
					desc = "CodeLens Action",
					mode = "n",
				},
				{
					"<leader>lq",
					"<cmd>lua vim.diagnostic.setqflist()<cr>",
					desc = "Quickfix",
					mode = "n",
				},
				{
					"<leader>lr",
					"<cmd>lua vim.lsp.buf.rename()<cr>",
					desc = "Rename",
					mode = "n",
				},
				{
					"<leader>ls",
					"<cmd>Telescope lsp_document_symbols<cr>",
					desc = "Document Symbols",
					mode = "n",
				},
				{
					"<leader>lw",
					"<cmd>Telescope diagnostics<cr>",
					desc = "Workspace Diagnostics",
					mode = "n",
				},
				{
					"<leader>ly",
					function()
						require("config.diagnostics").copy()
					end,
					desc = "Copy Diagnostic (location, source, code)",
					mode = "n",
				},

				-- Quickfix Group (]q/[q, ]Q/[Q are Neovim's own next/prev/last/first)
				{ "<leader>c", group = "Quickfix" },
				{ "<leader>co", "<cmd>copen<cr>", desc = "Open Quickfix", mode = "n" },
				{ "<leader>cc", "<cmd>cclose<cr>", desc = "Close Quickfix (keeps list)", mode = "n" },
				{
					"<leader>cp",
					function()
						require("config.quickfix").history("older")
					end,
					desc = "Older Quickfix List",
					mode = "n",
				},
				{
					"<leader>cn",
					function()
						require("config.quickfix").history("newer")
					end,
					desc = "Newer Quickfix List",
					mode = "n",
				},

				-- Markdown Group (buffer-local keys: lua/config/markdown.lua)
				{ "<leader>d", group = "Markdown" },

				-- Search Group
				{ "<leader>s", group = "Search" },
				{
					"<leader>sC",
					"<cmd>Telescope commands<cr>",
					desc = "Commands",
					mode = "n",
				},
				{
					"<leader>sM",
					"<cmd>Telescope man_pages<cr>",
					desc = "Man Pages",
					mode = "n",
				},
				{
					"<leader>sR",
					"<cmd>Telescope registers<cr>",
					desc = "Registers",
					mode = "n",
				},
				{
					"<leader>sb",
					"<cmd>Telescope git_branches<cr>",
					desc = "Checkout branch",
					mode = "n",
				},
				{
					"<leader>sc",
					"<cmd>Telescope colorscheme<cr>",
					desc = "Colorscheme",
					mode = "n",
				},
				{
					"<leader>sh",
					"<cmd>Telescope help_tags<cr>",
					desc = "Find Help",
					mode = "n",
				},
				{
					"<leader>sk",
					"<cmd>Telescope keymaps<cr>",
					desc = "Keymaps",
					mode = "n",
				},
				{
					"<leader>sr",
					"<cmd>Telescope oldfiles<cr>",
					desc = "Open Recent File",
					mode = "n",
				},
				{
					"<leader>sl",
					function()
						require("telescope.builtin").resume()
					end,
					desc = "Resume Last Picker",
					mode = "n",
				},

				-- Git signs
				{ "<leader>g", group = "Git" },
				{
					"<leader>gj",
					"<cmd>lua require 'gitsigns'.nav_hunk('next', {navigation_message = false})<cr>",
					desc = "Next Hunk",
				},
				{
					"<leader>gk",
					"<cmd>lua require 'gitsigns'.nav_hunk('prev', {navigation_message = false})<cr>",
					desc = "Prev Hunk",
				},
				{ "<leader>gp", "<cmd>lua require 'gitsigns'.preview_hunk()<cr>", desc = "Preview Hunk" },
				{
					"<leader>gr",
					"<cmd>lua require 'gitsigns'.reset_hunk()<cr>",
					desc = "Reset Hunk",
					mode = { "n" },
				},
				{
					"<leader>gr",
					function()
						require("gitsigns").reset_hunk({ vim.fn.line("."), vim.fn.line("v") })
					end,
					desc = "Reset Selected Hunk",
					mode = { "v" },
				},
				{ "<leader>gl", "<cmd>lua require 'gitsigns'.blame_line()<cr>", desc = "Blame" },
				{ "<leader>gR", "<cmd>lua require 'gitsigns'.reset_buffer()<cr>", desc = "Reset Buffer" },
				{
					"<leader>gs",
					"<cmd>lua require 'gitsigns'.stage_hunk()<cr>",
					desc = "Stage Hunk",
					mode = { "n" },
				},
				{
					"<leader>gs",
					function()
						require("gitsigns").stage_hunk({ vim.fn.line("."), vim.fn.line("v") })
					end,
					desc = "Stage Selected Hunk",
					mode = { "v" },
				},
				{ "<leader>gu", "<cmd>lua require 'gitsigns'.undo_stage_hunk()<cr>", desc = "Undo Stage Hunk" },
				{ "<leader>gd", "<cmd>Gitsigns diffthis HEAD<cr>", desc = "Git Diff" },

				-- Database Group
				{ "<leader>D", group = "Database" },
				{ "<leader>Du", "<cmd>DBUIToggle<cr>", desc = "Toggle DB UI", mode = "n" },
				{ "<leader>Da", "<cmd>DBUIAddConnection<cr>", desc = "Add Connection", mode = "n" },
				{ "<leader>Df", "<cmd>DBUIFindBuffer<cr>", desc = "Find Buffer", mode = "n" },

				-- Multiplexer Group (tmux or herdr, see config/multiplexer.lua)
				{ "<leader>T", group = "Multiplexer" },
				{
					"<leader>Tc",
					"<cmd>lua require('config.multiplexer').create_session()<cr>",
					desc = "Create/Switch Project Session",
					mode = "n",
				},
			})
		end,
	},
}
