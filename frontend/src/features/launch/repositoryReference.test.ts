import { describe, expect, it } from 'vitest'

import { parseRepositoryReference } from './repositoryReference'

describe('parseRepositoryReference', () => {
  it.each([
    ['https://github.com/Garmoska/coding-factory-calculator'],
    ['http://github.com/Garmoska/coding-factory-calculator'],
    ['https://github.com/Garmoska/coding-factory-calculator.git'],
    ['https://github.com/Garmoska/coding-factory-calculator/'],
    ['https://github.com/Garmoska/coding-factory-calculator?tab=readme-ov-file'],
    ['https://github.com/Garmoska/coding-factory-calculator/tree/main/app'],
    ['github.com/Garmoska/coding-factory-calculator'],
    ['www.github.com/Garmoska/coding-factory-calculator/'],
    ['git@github.com:Garmoska/coding-factory-calculator.git'],
    ['Garmoska/coding-factory-calculator'],
    ['  Garmoska/coding-factory-calculator  '],
  ])('parses %s', (value) => {
    expect(parseRepositoryReference(value)).toEqual({
      owner: 'Garmoska',
      name: 'coding-factory-calculator',
    })
  })

  it.each([
    [''],
    ['   '],
    ['Garmoska'],
    ['https://github.com/Garmoska'],
    ['https://gitlab.com/Garmoska/coding-factory-calculator'],
    ['https://example.com/Garmoska/coding-factory-calculator'],
    ['Garmoska/coding-factory-calculator/extra'],
    ['Garmoska/coding factory'],
    ['owner/'],
    ['/repo'],
  ])('rejects %s', (value) => {
    expect(parseRepositoryReference(value)).toBeNull()
  })
})
