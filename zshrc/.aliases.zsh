# Git aliases
alias gs='git status'
alias gc='git checkout'
alias gwr='git worktree remove'
alias gfo='git fetch origin'
alias gpo='git pull origin'
alias gr='git rebase -i --update-refs'

# Slim down the current repo's remote-tracking refs to just the default
# branch + tausman/*.
gslim() {
    local default_branch
    default_branch=$(git ls-remote --symref origin HEAD | awk '/^ref:/ {sub("refs/heads/", "", $2); print $2}')
    if [[ -z "$default_branch" ]]; then
        echo "Could not determine default branch"
        return 1
    fi
    echo "Default branch: $default_branch"

    git symbolic-ref --delete refs/remotes/origin/HEAD 2>/dev/null || true
    git for-each-ref --format='delete %(refname)' refs/remotes/origin/ | git update-ref --stdin 2>/dev/null || true
    git config --unset-all remote.origin.fetch 2>/dev/null || true
    git config --add remote.origin.fetch "+refs/heads/${default_branch}:refs/remotes/origin/${default_branch}"
    git config --add remote.origin.fetch '+refs/heads/tausman/*:refs/remotes/origin/tausman/*'
    git fetch origin
    git remote set-head origin "$default_branch"

    [ -d .jj ] || jj git init --colocate
    echo "Done."
}

# Git worktree add with tausman/ prefix
unalias gwa 2>/dev/null
gwa() {
    local repo_name=$(basename "$(git rev-parse --show-toplevel)")
    local branch_name="tausman/$1"
    if git worktree list --porcelain | grep -q "branch refs/heads/$branch_name"; then
        echo "Error: branch '$branch_name' is already checked out by another worktree"
        return 1
    elif git show-ref --verify --quiet refs/heads/"$branch_name"; then
        git worktree add ~/worktrees/"$repo_name"/"$1" "$branch_name"
    else
        git worktree add ~/worktrees/"$repo_name"/"$1" -b "$branch_name"
    fi
}

# Interactive rebase with fzf commit selection
gri() {
    local commit=$(git log --oneline --decorate | awk '{printf "%-10s %s\n", (NR==1 ? "HEAD" : "HEAD~"NR-1), $0}' | fzf | awk '{print $2}')
    if [[ -n "$commit" ]]; then
        git rebase -i --update-refs "$commit"^
    fi
}

# Checkout commit with fzf selection
# gcc() {
#     local commit=$(git log --oneline --decorate | awk '{printf "%-10s %s\n", (NR==1 ? "HEAD" : "HEAD~"NR-1), $0}' | fzf | awk '{print $2}')
#     if [[ -n "$commit" ]]; then
#         git checkout "$commit"
#     fi
# }

# Checkout branch with fzf selection
unalias gcb 2>/dev/null
gcb() {
    local branch=$(git branch -a --format='%(refname:short)' | fzf)
    if [[ -n "$branch" ]]; then
        git checkout "$branch"
    fi
}

# jj aliases
je() {
    if [[ $# -gt 0 ]]; then
        jj edit "$@"
    else
        local target=$(_jj_colored_bookmarks | fzf --ansi --header="Bookmarks (esc for commits)")
        target=${target% \*}  # strip current marker
        if [[ -z "$target" ]]; then
            target=$(jj log --no-graph -T 'change_id.short() ++ " " ++ description.first_line() ++ "\n"' | fzf | awk '{print $1}')
        fi
        [[ -n "$target" ]] && jj edit "$target"
    fi
}
jn() {
    if [[ $# -gt 0 ]]; then
        jj new "$@"
    else
        local target=$(_jj_colored_bookmarks | fzf --ansi --header="Bookmarks (esc for commits)")
        target=${target% \*}  # strip current marker
        if [[ -z "$target" ]]; then
            target=$(jj log --no-graph -T 'change_id.short() ++ " " ++ description.first_line() ++ "\n"' | fzf | awk '{print $1}')
        fi
        [[ -n "$target" ]] && jj new "$target"
    fi
}
alias js='jj status'
alias jd='jj describe'
alias jdm='jj describe -m'
alias jb='jj bookmark'

# Helper: returns colored bookmark list (green=trunk, red=merged into trunk, *=current)
_jj_colored_bookmarks() {
    local bookmarks=$(jj bookmark list 2>/dev/null | grep -v '^ ' | grep -v '(deleted)' | grep -v '^Hint:' | cut -d: -f1 | sort -u)
    local trunk=$(jj log -r 'trunk()' --no-graph -T 'bookmarks' 2>/dev/null | tr -d '*\n' | cut -d'@' -f1)
    local current=$(jj log -r '@' --no-graph -T 'bookmarks' 2>/dev/null | tr -d '*\n' | cut -d'@' -f1)
    for b in ${(f)bookmarks}; do
        local suffix=""
        [[ "$b" == "$current" ]] && suffix=" *"
        if [[ "$b" == "$trunk" ]]; then
            # Green for trunk
            printf '\033[32m%s%s\033[0m\n' "$b" "$suffix"
        elif [[ -n $(jj log -r "$b & ::trunk()" --no-graph -T 'change_id' 2>/dev/null) ]]; then
            # Red for merged into trunk
            printf '\033[31m%s%s\033[0m\n' "$b" "$suffix"
        else
            printf '%s%s\n' "$b" "$suffix"
        fi
    done
}

jbs() {
    local bookmark=$(_jj_colored_bookmarks | fzf --ansi --header="Select bookmark to set")
    bookmark=${bookmark% \*}  # strip current marker
    [[ -n "$bookmark" ]] && jj bookmark set "$bookmark"
}

alias jbc='jj bookmark create'

jbd() {
    local selected=$(_jj_colored_bookmarks | fzf -m --ansi --header="Select bookmarks to delete (TAB to multi-select, red=merged, green=trunk)")
    if [[ -n "$selected" ]]; then
        echo "$selected" | while read -r b; do
            b=${b% \*}  # strip current marker
            jj bookmark delete "$b"
        done
    fi
}
alias jbl='jj bookmark list'
alias jl='jj log'
alias jfetch='jj git fetch'
alias jpush='jj git push'
alias jpushd='jj git push --deleted'
alias jinit='jj git init --git-repo .'
jpr() {
    local head="$1"

    if [[ -z "$head" ]]; then
        # No argument: use bookmark on current commit
        head=$(jj log -r @ -T 'bookmarks' --no-graph 2>/dev/null | tr -d '*\n' | cut -d'@' -f1)
        if [[ -z "$head" ]]; then
            echo "error: no bookmark on current commit and none specified" >&2
            return 1
        fi
    else
        # Validate the bookmark exists
        if ! jj bookmark list 2>/dev/null | grep -q "^${head}:"; then
            echo "error: bookmark '$head' does not exist" >&2
            return 1
        fi
    fi

    # Try to get existing PR URL
    local url
    url=$(GH_PAGER= gh pr view "$head" --json url -q .url 2>/dev/null)
    if [[ -n "$url" ]]; then
        echo "$url"
        return 0
    fi

    # No PR yet -- create one
    local title=$(jj log -r "$head" --no-graph -T 'description.first_line()')
    local default_base=$(jj log -r "latest(ancestors(${head}-) & bookmarks())" --no-graph -T 'bookmarks' 2>/dev/null | tr -d '*\n' | cut -d'@' -f1)
    local base=$(_jj_colored_bookmarks | awk -v def="$default_base" 'BEGIN{print def} $0!=def && $0!~"^"def" \\*$"{print}' | fzf --ansi --header="Select base bookmark (default: $default_base)")
    base=${base% \*}  # strip current marker
    [[ -z "$base" ]] && return 1
    gh pr create --title "$title" --head "$head" --base "$base"
}
alias jspi='jj split -i'
alias jr='jj rebase'
alias ju='jj undo'
alias jol='jj op log'
alias jor='jj op restore'
alias ja='jj abandon'
alias jshow='jj show'
alias jdiff='jj diff'

# ssh aliases
# Connect to a workspace WITH the tmux auth bootstrap (RemoteCommand). Plain
# `ssh` skips it — see ~/.ssh/workspaces/01-auth.config (gated on WS_TMUX).
alias wssh='WS_TMUX=1 ssh'

n()
{
    # Block nesting of nnn in subshells
    [ "${NNNLVL:-0}" -eq 0 ] || {
        echo "nnn is already running"
        return
    }

    # The behaviour is set to cd on quit (nnn checks if NNN_TMPFILE is set)
    # If NNN_TMPFILE is set to a custom path, it must be exported for nnn to
    # see. To cd on quit only on ^G, remove the "export" and make sure not to
    # use a custom path, i.e. set NNN_TMPFILE *exactly* as follows:
    #      NNN_TMPFILE="${XDG_CONFIG_HOME:-$HOME/.config}/nnn/.lastd"
    NNN_TMPFILE="${XDG_CONFIG_HOME:-$HOME/.config}/nnn/.lastd"

    # Unmask ^Q (, ^V etc.) (if required, see `stty -a`) to Quit nnn
    # stty start undef
    # stty stop undef
    # stty lwrap undef
    # stty lnext undef

    # The command builtin allows one to alias nnn to n, if desired, without
    # making an infinitely recursive alias
    command nnn "$@"

    [ ! -f "$NNN_TMPFILE" ] || {
        . "$NNN_TMPFILE"
        rm -f -- "$NNN_TMPFILE" > /dev/null
    }
}
