# Here, not in config.fish, and first by its name: fish reads conf.d before
# config.fish, and nvm.fish puts nvm_default_version's node on PATH, which
# must come ahead of Homebrew's.
#
# Homebrew, from whichever prefix holds it (Apple Silicon, Intel Mac, Linux)
# or the one HOMEBREW_PREFIX names (set by a parent shell): the variables
# `brew shellenv` exports, set without starting brew, per shell rather than as
# universal variables. Unlike `brew shellenv`, PATH entries already present
# stay where they are: moving Homebrew to the front in a nested shell would
# put it ahead of a virtualenv or a project's own tools.
if not set -q HOMEBREW_PREFIX
    for prefix in /opt/homebrew /usr/local /home/linuxbrew/.linuxbrew
        if test -x $prefix/bin/brew
            set -gx HOMEBREW_PREFIX $prefix
            break
        end
    end
end
if set -q HOMEBREW_PREFIX
    set -q HOMEBREW_CELLAR; or set -gx HOMEBREW_CELLAR $HOMEBREW_PREFIX/Cellar
    if not set -q HOMEBREW_REPOSITORY
        # Intel Macs and Linux keep Homebrew's own repository in a subfolder.
        set -gx HOMEBREW_REPOSITORY $HOMEBREW_PREFIX
        test -d $HOMEBREW_PREFIX/Homebrew; and set HOMEBREW_REPOSITORY $HOMEBREW_PREFIX/Homebrew
    end
    fish_add_path --path $HOMEBREW_PREFIX/bin $HOMEBREW_PREFIX/sbin
    # An empty entry (a trailing colon) keeps info's own folders.
    set -q INFOPATH; or set -gx INFOPATH ''
    contains -- $HOMEBREW_PREFIX/share/info $INFOPATH
    or set -gx INFOPATH $HOMEBREW_PREFIX/share/info $INFOPATH
end
set -gx HOMEBREW_NO_ASK 1
