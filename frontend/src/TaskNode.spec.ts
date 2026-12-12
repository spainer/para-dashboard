/**
 * Behavior tests for the task row (TaskNode.vue, issue #26) at its
 * observable boundary: the rendered row and its nesting, the overdue
 * indicator for open tasks past their calendar due date, and the optional
 * Source App link. Dates are computed relative to the run-time today, so no
 * fixture hard-codes a date that could stop being past or future.
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import TaskNode from './TaskNode.vue'
import type { ContentsTask } from './stream'

/** One task row fixture, in the shape the contents stream delivers. */
function task(overrides: Partial<ContentsTask> = {}): ContentsTask {
  return {
    title: 'Book flights',
    relativePath: 'Tasks/trip-planning/book-flights.md',
    status: 'open',
    children: [],
    ...overrides,
  }
}

/**
 * Today's local calendar date offset by ``days``, in YYYY-MM-DD — the due
 * date's own format, computed at run time.
 */
function isoDateFromToday(days: number): string {
  const date = new Date()
  date.setDate(date.getDate() + days)
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day}`
}

describe('task row', () => {
  it('renders the title, the status, and the due date', () => {
    const wrapper = mount(TaskNode, {
      props: { task: task({ dueDate: '2024-03-01' }) },
    })
    expect(wrapper.text()).toContain('Book flights')
    expect(wrapper.text()).toContain('open')
    expect(wrapper.text()).toContain('due 2024-03-01')
  })

  it('renders direct children in order, nested under the row', () => {
    const wrapper = mount(TaskNode, {
      props: {
        task: task({
          children: [
            task({ title: 'Choose airline', status: 'completed' }),
            task({ title: 'Reserve seat' }),
          ],
        }),
      },
    })
    // One nested list of direct children, each with its own status: the
    // child statuses are independent of the parent's.
    const childList = wrapper.get('ul')
    const childRows = childList.findAll('li')
    expect(childRows).toHaveLength(2)
    expect(childRows[0]!.text()).toContain('Choose airline')
    expect(childRows[0]!.text()).toContain('completed')
    expect(childRows[1]!.text()).toContain('Reserve seat')
  })

  it('renders nested subtasks recursively, to any depth', () => {
    const wrapper = mount(TaskNode, {
      props: {
        task: task({
          children: [
            task({
              title: 'Choose airline',
              status: 'completed',
              children: [task({ title: 'Compare prices' })],
            }),
          ],
        }),
      },
    })
    expect(wrapper.text()).toContain('Compare prices')
    // The root row plus the nested level: two lists in the tree.
    expect(wrapper.findAll('ul')).toHaveLength(2)
  })

  it('omits the due-date span when the task carries none', () => {
    const wrapper = mount(TaskNode, { props: { task: task() } })
    expect(wrapper.text()).not.toContain('due')
  })
})

describe('overdue indicator', () => {
  it('flags an open task past its due date as overdue', () => {
    const wrapper = mount(TaskNode, {
      props: { task: task({ status: 'open', dueDate: isoDateFromToday(-1) }) },
    })
    expect(wrapper.text()).toContain('overdue')
  })

  it('does not flag a completed task, whatever its due date', () => {
    const wrapper = mount(TaskNode, {
      props: { task: task({ status: 'completed', dueDate: isoDateFromToday(-30) }) },
    })
    expect(wrapper.text()).not.toContain('overdue')
  })

  it('does not flag a task due today or later', () => {
    const today = mount(TaskNode, {
      props: { task: task({ dueDate: isoDateFromToday(0) }) },
    })
    expect(today.text()).not.toContain('overdue')
    const future = mount(TaskNode, {
      props: { task: task({ dueDate: isoDateFromToday(1) }) },
    })
    expect(future.text()).not.toContain('overdue')
  })

  it('does not flag a task without a due date', () => {
    const wrapper = mount(TaskNode, { props: { task: task() } })
    expect(wrapper.text()).not.toContain('overdue')
  })
})

describe('source link', () => {
  it('shows the Source App link only when the task carries one', () => {
    const without = mount(TaskNode, { props: { task: task() } })
    expect(without.find('a').exists()).toBe(false)

    const withSource = mount(TaskNode, {
      props: {
        task: task({ sourceUrl: 'https://tasks.example.com/travel/book-flights' }),
      },
    })
    const link = withSource.get('a')
    expect(link.attributes('href')).toBe(
      'https://tasks.example.com/travel/book-flights',
    )
    expect(link.attributes('target')).toBe('_blank')
    expect(link.attributes('rel')).toBe('noopener noreferrer')
    expect(link.text()).toBe('Open in source')
  })
})