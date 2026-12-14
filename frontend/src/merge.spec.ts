/**
 * Pure merge tests for the client-side grouping rule (issue #22): entities
 * from different Providers group by ``(category, entityRef)``, the merged
 * display name comes from the lowest contributing Provider ID by Unicode
 * code-point order, and the four PARA categories always render in order.
 */

import { describe, expect, it } from 'vitest'

import { mergeEntities, type MergedEntity } from './merge'
import type { Entity, ProviderResult } from './stream'

function entity(
  category: Entity['category'],
  entityRef: string,
  name: string,
): Entity {
  return { category, entityRef, name, contentsUrl: `/api/v1/${category}/${entityRef}` }
}

function result(
  providerId: string,
  entities: Entity[],
  status: ProviderResult['status'] = 'success',
): ProviderResult {
  return { providerId, status, entities, errors: [] }
}

function names(branches: ReturnType<typeof mergeEntities>): Record<string, string[]> {
  const out: Record<string, string[]> = {}
  for (const branch of branches) {
    out[branch.category] = branch.entities.map((entity) => entity.name)
  }
  return out
}

describe('mergeEntities', () => {
  it('groups entities by category plus entityRef across Providers', () => {
    const branches = mergeEntities([
      result('alpha', [entity('projects', 'travel', 'Travel')]),
      result('beta', [entity('projects', 'travel', 'travel')]),
    ])

    const projects = branches.find((branch) => branch.category === 'projects')
    expect(projects?.entities).toHaveLength(1)
    const [travel] = projects!.entities
    expect(travel.contributors).toEqual(['alpha', 'beta'])
    // The lowest Provider ID by code-point order (alpha < beta) supplies the
    // display name, regardless of which Provider reported first.
    expect(travel.name).toBe('Travel')
  })

  it('merges three Provider listings of the journey entity into one row', () => {
    // The acceptance journey (backend/tests/test_acceptance_journey.py):
    // the File and Markdown plugins list the "Travel" directory, the Task
    // plugin maps onto "travel" — the same logical entity from three
    // Providers. "files" is the lowest ID by code point, so its spelling
    // supplies the merged display name.
    const branches = mergeEntities([
      result('files', [entity('projects', 'travel', 'Travel')]),
      result('notes', [entity('projects', 'travel', 'Travel')]),
      result('tasks', [entity('projects', 'travel', 'travel')]),
    ])

    const projects = branches.find((branch) => branch.category === 'projects')
    expect(projects?.entities).toHaveLength(1)
    const [travel] = projects!.entities
    expect(travel.entityRef).toBe('travel')
    expect(travel.name).toBe('Travel')
    expect(travel.contributors).toEqual(['files', 'notes', 'tasks'])
  })

  it('takes the display name from the lowest Provider ID, not the stream order', () => {
    const branches = mergeEntities([
      result('zeta', [entity('areas', 'health', 'Health (Zeta)')]),
      result('alpha', [entity('areas', 'health', 'Health (Alpha)')]),
      result('mid', [entity('areas', 'health', 'Health (Mid)')]),
    ])

    const areas = branches.find((branch) => branch.category === 'areas')
    expect(areas?.entities[0].name).toBe('Health (Alpha)')
    expect(areas?.entities[0].contributors).toEqual(['alpha', 'mid', 'zeta'])
  })

  it('orders code points, not UTF-16 units, when picking the display name', () => {
    // U+FF01 sorts before U+1F600 by code point, but after it by UTF-16 code
    // units (the emoji's leading surrogate D83D is below FF01). The rule is
    // code-point order, so "b\uFF01" is the lowest ID and supplies the name.
    const fullwidth = 'b\uFF01'
    const emoji = 'b\u{1F600}'
    const branches = mergeEntities([
      result(emoji, [entity('resources', 'x', 'From emoji')]),
      result(fullwidth, [entity('resources', 'x', 'From fullwidth')]),
    ])

    const resources = branches.find((branch) => branch.category === 'resources')
    expect(resources?.entities[0].name).toBe('From fullwidth')
    expect(resources?.entities[0].contributors).toEqual([fullwidth, emoji])
  })

  it('keeps the same normalized name in different categories apart', () => {
    const branches = mergeEntities([
      result('alpha', [entity('projects', 'travel', 'Travel')]),
      result('beta', [entity('areas', 'travel', 'Travel guide')]),
    ])

    const projects = branches.find((branch) => branch.category === 'projects')
    const areas = branches.find((branch) => branch.category === 'areas')
    expect(projects?.entities).toHaveLength(1)
    expect(areas?.entities).toHaveLength(1)
    expect(projects?.entities[0].contributors).toEqual(['alpha'])
    expect(areas?.entities[0].contributors).toEqual(['beta'])
  })

  it('sorts merged entities within a category by display name', () => {
    const branches = mergeEntities([
      result('alpha', [
        entity('projects', 'website-redesign', 'Website Redesign'),
        entity('projects', 'travel', 'Travel'),
        entity('projects', 'home-server', 'Home Server'),
      ]),
    ])

    const projects = branches.find((branch) => branch.category === 'projects')
    expect(
      projects?.entities.map((entity) => entity.name),
    ).toEqual(['Home Server', 'Travel', 'Website Redesign'])
  })

  it('includes entities from partial reads and skips none', () => {
    const branches = mergeEntities([
      result('alpha', [entity('archives', 'backups', '2024 Backups')], 'partial'),
      result('beta', [], 'failed'),
    ])

    const archives = branches.find((branch) => branch.category === 'archives')
    expect(archives?.entities.map((entity) => entity.name)).toEqual([
      '2024 Backups',
    ])
  })

  it('always renders the four categories in PARA order, empty ones included', () => {
    const branches = mergeEntities([
      result('alpha', [entity('resources', 'recipes', 'Recipe Index')]),
    ])

    expect(branches.map((branch) => branch.category)).toEqual([
      'projects',
      'areas',
      'resources',
      'archives',
    ])
    expect(
      branches.every((branch) => Array.isArray(branch.entities)),
    ).toBe(true)
    const resources = branches.find((branch) => branch.category === 'resources')
    expect(resources?.entities).toHaveLength(1)
  })

  it('returns empty branches for an empty stream', () => {
    const branches = mergeEntities([])
    expect(branches.map((branch) => branch.category)).toEqual([
      'projects',
      'areas',
      'resources',
      'archives',
    ])
    for (const branch of branches) {
      expect(branch.entities).toEqual([])
    }
  })

  it('carries the entityRef and category through for links', () => {
    const merged: MergedEntity[] = mergeEntities([
      result('alpha', [entity('areas', 'gym membership', 'Gym Membership')]),
    ]).flatMap((branch) => branch.entities)

    expect(merged[0]).toMatchObject({
      category: 'areas',
      entityRef: 'gym membership',
    })
  })
})
