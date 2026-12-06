# Sourced by the board scripts to pick the board's SSH target. In order:
#   1. $BOARD, if set:            BOARD=arduino@10.247.137.88 board/deploy_board.sh
#   2. the file board/.board:     echo arduino@10.247.137.88 > board/.board   (not in git)
#   3. arduino@airfour.local      (home network; rm board/.board to go back)
_board_file="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/.board"
if [ -z "${BOARD:-}" ]; then
  if [ -s "$_board_file" ]; then
    BOARD=$(tr -d '[:space:]' < "$_board_file")
  else
    BOARD=arduino@airfour.local
  fi
fi
export BOARD
