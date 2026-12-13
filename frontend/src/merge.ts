/**
 * Client-side merge of the entity list stream (issue #22).
 *
 * Entities from different Providers group by ``(category, entityRef)`` — the
 * logical address the contract defines. The merged display name comes from
 * the lowest contributing Provider ID by Unicode code-point order, so the
 * spelling is deterministic no matter which Provider answered first or how
 * the stream ordered its result lines.
 *
 * Progressive rendering (#27) calls ``mergeEntities`` on every stream
 * snapshot, so a partial result set merges exactly like a complete one.
 * A targeted Provider retry only replaces that Provider's result line and
 * re-merges; the deterministic ordering keeps the rest of the tree stable.
 */

import type { Category, Entity, ProviderResult } from './stream'

/** One logical entity after merging across Providers. */
export interface MergedEntity {
  category: Category
  entityRef: string
  /** Display name from the lowest contributing Provider ID. */
  name: string
  /** Contributing Provider IDs, code-point order (the name source first). */
  contributors: string[]
}

/** One PARA category and its merged entities. */
export interface CategoryBranch {
  category: Category
  entities: MergedEntity[]
}

/** The PARA order the tree always renders in. */
const CATEGORY_ORDER: readonly Category[] = [
  'projects',
  'areas',
  'resources',
  'archives',
]

/**
 * Compare two strings by Unicode code point, not UTF-16 code unit, so the
 * ordering rule is the one the domain documents (astral characters sort
 * above U+FFFF, unlike a raw JavaScript comparison).
 */
function compareCodePoints(a: string, b: string): number {
  const aCodePoints = Array.from(a)
  const bCodePoints = Array.from(b)
  const shared = Math.min(aCodePoints.length, bCodePoints.length)
  for (let index = 0; index < shared; index += 1) {
    const aPoint = aCodePoints[index].codePointAt(0) as number
    const bPoint = bCodePoints[index].codePointAt(0) as number
    if (aPoint !== bPoint) {
      return aPoint - bPoint
    }
  }
  return aCodePoints.length - bCodePoints.length
}

interface MergeGroup {
  category: Category
  entityRef: string
  /** Contributing (Provider ID, reported name) pairs. */
  contributions: { providerId: string; name: string }[]
}

/**
 * Merge every Provider result into the four PARA category branches, always
 * in PARA order. Entities from partial reads are included; failed reads
 * carry none per the contract, so they contribute nothing.
 */
export function mergeEntities(results: ProviderResult[]): CategoryBranch[] {
  const groups = new Map<string, MergeGroup>()

  for (const result of results) {
    for (const entity of result.entities) {
      const key = `${entity.category}\u0000${entity.entityRef}`
      let group = groups.get(key)
      if (group === undefined) {
        group = {
          category: entity.category,
          entityRef: entity.entityRef,
          contributions: [],
        }
        groups.set(key, group)
      }
      group.contributions.push({
        providerId: result.providerId,
        name: entity.name,
      })
    }
  }

  const branches: CategoryBranch[] = CATEGORY_ORDER.map((category) => ({
    category,
    entities: [],
  }))
  const byCategory = new Map<Category, CategoryBranch>(
    branches.map((branch) => [branch.category, branch]),
  )

  for (const group of groups.values()) {
    const sorted = [...group.contributions].sort((left, right) =>
      compareCodePoints(left.providerId, right.providerId),
    )
    const merged: MergedEntity = {
      category: group.category,
      entityRef: group.entityRef,
      name: sorted[0].name,
      contributors: sorted.map((contribution) => contribution.providerId),
    }
    byCategory.get(group.category)?.entities.push(merged)
  }

  for (const branch of branches) {
    branch.entities.sort((left, right) =>
      compareCodePoints(left.name, right.name),
    )
  }
  return branches
}
