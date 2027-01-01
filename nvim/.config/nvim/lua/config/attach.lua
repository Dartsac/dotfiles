-- lua/config/attach.lua

-- Started without anything to open: go to the project's first Harpoon entry.
-- fish's `v` sets NVIM_NO_HARPOON when it has arguments. It is for this Neovim
-- alone, not for one started from it (in a :terminal, say).
local no_harpoon = vim.env.NVIM_NO_HARPOON
vim.env.NVIM_NO_HARPOON = nil
if no_harpoon or vim.fn.argc() > 0 then
	return
end
-- Piped text (-), an error file (-q) and a session or script (-S) say where to
-- start, also where that is an empty window. Letters combine (-nS), except
-- after -c, -t and -V, which the rest of the argument belongs to.
for _, arg in ipairs(vim.v.argv) do
	if arg == "-" or arg:find("^%-[^ctV-]*[qS]") then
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
	-- A command (+Man!) or text piped without the - has opened something.
	local lines = vim.api.nvim_buf_get_lines(0, 0, 2, false)
	local empty = #lines == 1 and lines[1] == ""
	if vim.api.nvim_buf_get_name(0) ~= "" or vim.bo.buftype ~= "" or not empty then
		return
	end
	-- Not always 1: a line left blank in the quick menu is a gap.
	local list = harpoon:list()
	list:select(vim.fn.min(vim.tbl_keys(list.items)))
end)
