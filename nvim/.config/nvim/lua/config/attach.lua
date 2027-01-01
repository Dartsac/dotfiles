-- lua/config/attach.lua

-- Started without anything to open: go to the project's first Harpoon entry.
-- fish's `v` sets NVIM_NO_HARPOON when it has arguments. It is for this Neovim
-- alone, not for one started from it (in a :terminal, say).
local no_harpoon = vim.env.NVIM_NO_HARPOON
vim.env.NVIM_NO_HARPOON = nil
if no_harpoon or vim.fn.argc() > 0 then
	return
end
-- A session or script (-S) and an error file (-q) say where to start, also
-- where that is an empty window.
for _, arg in ipairs(vim.v.argv) do
	if arg:find("^%-[qS]") then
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
	-- argc() does not count what piped text (nvim -) or a command (+Man!) opened.
	local lines = vim.api.nvim_buf_get_lines(0, 0, 2, false)
	local empty = #lines == 1 and lines[1] == ""
	if vim.api.nvim_buf_get_name(0) ~= "" or vim.bo.buftype ~= "" or not empty then
		return
	end
	harpoon:list():select(1)
end)
