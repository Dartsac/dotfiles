local filetypes = { "html", "css", "javascriptreact", "typescriptreact", "vue", "svelte", "xml" }

return {
	"mattn/emmet-vim",
	ft = filetypes,
	init = function()
		-- Its keys start with <C-y>, which scrolls: map them in its files only.
		vim.g.user_emmet_install_global = 0
	end,
	config = function()
		vim.api.nvim_create_autocmd("FileType", { pattern = filetypes, command = "EmmetInstall" })
	end,
}
