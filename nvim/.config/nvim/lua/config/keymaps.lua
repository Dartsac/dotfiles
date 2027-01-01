local opts = { noremap = true, silent = true }
local keymap = vim.api.nvim_set_keymap

-- Mappings
keymap("n", "<S-l>", ":bnext<CR>", opts)
keymap("n", "<S-h>", ":bprevious<CR>", opts)
keymap("n", "<C-d>", "<C-d>zz", opts)
keymap("n", "<C-u>", "<C-u>zz", opts)
keymap("n", "n", "n<Plug>SearchIndexzzzv", opts)
keymap("n", "N", "N<Plug>SearchIndexzzzv", opts)

-- Insert --
keymap("i", "jk", "<ESC>", opts)
keymap("i", "kj", "<ESC>", opts)

-- Visual --
keymap("v", "<", "<gv", opts)
keymap("v", ">", ">gv", opts)

-- Visual Block --
keymap("x", "J", ":move '>+1<CR>gv=gv", opts)
keymap("x", "K", ":move '<-2<CR>gv=gv", opts)
keymap("x", "<leader>p", "P", opts) -- paste over the selection, keep the register

-- Move between Neovim windows and tmux/herdr panes with the same keys
-- (tmux.conf and herdr's navigate.sh pass Ctrl-h/j/k/l through to Neovim).
for key, direction in pairs({ ["<C-h>"] = "h", ["<C-j>"] = "j", ["<C-k>"] = "k", ["<C-l>"] = "l", ["<C-\\>"] = "p" }) do
	vim.keymap.set({ "n", "v", "i" }, key, function()
		require("config.multiplexer").navigate(direction)
	end, { silent = true, desc = "Navigate window/pane " .. direction })
end
