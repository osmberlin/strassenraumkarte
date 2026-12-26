import { expect, test } from 'bun:test'

import { labelPiece } from './line-label'

const middle = (l: [number, number][]) => [(l[0]![0] + l.at(-1)![0]) / 2, (l[0]![1] + l.at(-1)![1]) / 2]

test('the label sits in the middle of the whole line', () => {
  expect(middle(labelPiece([[0, 0], [30, 0], [100, 0]], 20, 1))).toEqual([50, 0])
})

test('a line shorter than the text stays whole', () => {
  expect(labelPiece([[0, 0], [10, 0]], 20, 1)).toEqual([[0, 0], [10, 0]])
})

test('the label moves off a corner in the middle, as little as possible', () => {
  const piece = labelPiece([[0, 0], [50, 0], [50, 50]], 20, 1)
  expect(piece.every((p) => p[1] === 0) || piece.every((p) => p[0] === 50)).toBe(true)
  expect(Math.abs(middle(piece)[0]! - 40) < 1.1 || Math.abs(middle(piece)[1]! - 10) < 1.1).toBe(true)
})

test('a point given twice is no bend', () => {
  expect(middle(labelPiece([[0, 0], [0, 50], [0, 50], [0, 100]], 20, 1))).toEqual([0, 50])
})
