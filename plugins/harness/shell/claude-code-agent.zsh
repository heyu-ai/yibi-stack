# 快照 shell 是非互動的；互動終端就算繼承了 CLAUDECODE 也不改（人還在，該詢問）
if [[ -n "${CLAUDECODE:-}" && ! -o interactive ]]; then
  setopt no_nomatch
  # 用具名函式：repo 的 lint 以 bash -n 檢查 .zsh，認不得匿名函式
  function _yibi_drop_interactive_alias {
    emulate -L zsh
    setopt extendedglob
    local name word cmd
    for name in cp mv; do
      cmd=
      for word in ${(Q)${(z)aliases[$name]}}; do
        if [[ -z $cmd ]]; then
          case $word in
            nocorrect|noglob|command|builtin) ;;
            *) cmd=${word:t} ;;
          esac
          # 第一個指令字不是 cp/mv 本身時（rsync、sudo），它的 -i 意思不同
          [[ -z $cmd || $cmd == $name || $cmd == g$name ]] || break
        elif [[ $word == -- ]]; then
          break
        elif [[ $word == --interactive || $word == -[[:alpha:]]#i[[:alpha:]]# ]]; then
          unalias "$name"
          break
        fi
      done
    done
  }
  _yibi_drop_interactive_alias
  unfunction _yibi_drop_interactive_alias
fi
