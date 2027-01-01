-- lua/config/attach.lua

-- Started as a bare `nvim`: go to the project's first Harpoon entry. Any
-- argument says where to start instead: a file, a session, a command. Neovim
-- adds --embed itself when it runs in a terminal.
for i = 2, #vim.v.argv do
	if vim.v.argv[i] ~= "--embed" then
		return
	end
end

local ok, harpoon = pcall(require, "harpoon")
if not ok or vim.tbl_isempty(harpoon:list().items) then
	return
end

-- Don't show the splash
vim.opt.shortmess:append("I")
-- Jump *after* all startup-autocmds run
vim.schedule(function()
	-- Text piped into a bare `nvim` is in the buffer.
	local lines = vim.api.nvim_buf_get_lines(0, 0, -1, false)
	if #lines > 1 or lines[1] ~= "" then
		return
	end
	harpoon:list():select(1)
end)
