if [[ -n "${CLAUDECODE:-}" ]]; then
  setopt no_nomatch
  # 用具名函式：repo 的 lint 以 bash -n 檢查 .zsh，認不得匿名函式
  function _yibi_drop_interactive_alias {
    emulate -L zsh
    setopt extendedglob
    local name flag
    for name in cp mv; do
      for flag in ${(Q)${(z)aliases[$name]}}; do
        if [[ $flag == -- ]]; then
          break
        fi
        if [[ $flag == --interactive || $flag == -[[:alpha:]]#i[[:alpha:]]# ]]; then
          unalias "$name"
          break
        fi
      done
    done
  }
  _yibi_drop_interactive_alias
  unfunction _yibi_drop_interactive_alias
fi
