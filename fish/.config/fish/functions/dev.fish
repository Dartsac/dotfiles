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
                # Attach to this directory's session, laying it out only if new.
                # Named as the tmux package's sessionizer names it, so each
                # finds the other's: . and : become _.
                set -l session_name (basename (pwd) | string replace -ra '[.:]' _)
                if tmux has-session -t "=$session_name" 2>/dev/null
                    tmux attach-session -t "=$session_name"
                else
                    # tmux expands these as formats, in which #(command)
                    # runs: double each #, except before a [, where tmux
                    # keeps every # as it is.
                    set -l literal (string replace -ra '#(?!#*\[)' '##' -- $session_name (pwd))
                    tmux new-session -s $literal[1] -c $literal[2] -n $literal[1] \; \
                        send-keys v C-m \; \
                        split-window -v -p 20 \;
                end
            end
    end
end
