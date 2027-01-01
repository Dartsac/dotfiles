# ~/.config/fish/functions/dev.fish
# Neovim on top, a shell in the bottom 20%, in the multiplexer that applies here.
function dev
    switch (multiplexer)
        case herdr
            if test "$HERDR_ENV" = 1
                # Inside herdr: split this pane
                herdr pane split --current --direction down --ratio 0.8 --focus >/dev/null
                and herdr pane run $HERDR_PANE_ID 'nvim .' >/dev/null
            else
                # Open this directory's workspace, laying it out only if new
                set -l opened (python3 ~/.config/herdr/scripts/project-picker.py --default-session --json (pwd))
                or return
                # The picker printed nothing: its question was cancelled (Esc), so do not attach.
                test -n "$opened"; or return 0
                set -l root_pane (printf '%s' $opened | jq -r '.root_pane_id // empty')
                if test -n "$root_pane"
                    herdr pane run $root_pane v >/dev/null
                    and herdr pane split $root_pane --direction down --ratio 0.8 --focus >/dev/null
                end
                # The picker has focused the workspace: attach without the
                # herdr function, which would run the picker again.
                command herdr
            end
        case tmux
            if test -n "$TMUX"
                # Inside a tmux session: split this pane
                tmux split-window -v -p 20
                tmux send-keys -t "$TMUX_PANE" 'nvim .' C-m
            else
                # Attach to this directory's session, laying it out only if new
                set -l session_name
                if set session_name (_dev_tmux_session)
                    tmux attach-session -t "=$session_name"
                else
                    # tmux expands these as formats, in which #(command)
                    # runs: double each #, except before a [, where tmux
                    # keeps every # as it is.
                    set -l literal (string replace -ra '#(?!#*\[)' '##' -- $session_name (pwd))
                    tmux new-session -s $literal[1] -c $literal[2] -n (path basename -- $literal[1]) \; \
                        send-keys v C-m \; \
                        split-window -v -p 20 \;
                end
            end
    end
end

function _dev_tmux_session --description "Print the name of this directory's tmux session; fail if it does not run"
    # Named and found as the tmux package's scripts/sessionizer.py and Neovim's
    # lua/config/multiplexer.lua do, so each finds the others' sessions: . and
    # : become _, and where another directory's session has the name, the
    # directories above are added: two/web.
    # -u: a name or path is not ASCII alone, whatever the locale says.
    set -l sessions (tmux -u list-sessions -F '#{session_name}:#{session_path}' 2>/dev/null)
    set -l real (path resolve -- (pwd))
    set -l parts (pwd | string trim -c / | string replace -ra '[.:]' _ | string split /)
    set -l name
    set -l free
    for part in $parts[-1..1]
        set name (string join / -- $part $name)
        test -n "$name"; or set name root
        set -l pattern (string escape --style=regex -- $name)
        set -l session_path
        if not set session_path (string match -rg "^$pattern:(.*)" -- $sessions)
            set -q free[1]; or set free $name
            continue
        end
        # A restored session starts where its first pane was, below its
        # directory or elsewhere, and one made by hand anywhere. Its directory
        # is the nearest of that name at or above its start; with none there,
        # it is taken for this one's.
        set -l named (string replace -ra '[.:]' _ -- $session_path | string match -r "^.*/$pattern(?=/|\$)")
        if test -z "$named"
            or test (string sub -l (string length -- $named) -- $session_path | path resolve) = $real
            echo $name
            return
        end
    end
    set -q free[1]; and echo $free; or echo $name
    return 1
end
