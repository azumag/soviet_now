export function holdClickBoardX(safeGameX, calibration, dropXToPixel) {
  const { board } = calibration;
  if (Number.isFinite(safeGameX)) return dropXToPixel(safeGameX, calibration);
  return board.left + Math.floor(board.width / 2);
}
