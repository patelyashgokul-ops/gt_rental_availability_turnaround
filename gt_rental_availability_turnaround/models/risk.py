import logging
from datetime import timedelta
from uuid import uuid4

from psycopg2 import Error as DatabaseError

from odoo import _, api, fields, models
from odoo.fields import Domain
from odoo.exceptions import ValidationError

from .operations import clean
from .planning import MODULE, authorize, serialize

_logger = logging.getLogger(__name__)
LEVELS = [('1', 'Critical'), ('2', 'High'), ('3', 'Medium')]
UNKNOWN = "Availability uncertain — equipment has not been returned and no reliable return estimate is available."


def booking_scope(env):
    if env.su:
        # Match ORM search semantics. The system user need not have rental groups.
        return Domain.TRUE
    # Odoo evaluates record-rule domains under sudo. Embed the reader's
    # actual booking restrictions before that evaluation.
    return Domain('booking_id', 'any', env['gt.rental.booking']._access_domain('read'))


class Conflict(models.Model):
    _name = 'gt.rental.conflict'
    _description = 'Rental conflict'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'severity, pickup_at, detected, id'

    name = fields.Char(required=True, default=lambda self: 'RC-' + uuid4().hex[:14].upper())
    line_id = fields.Many2one('gt.rental.booking.line', required=True, ondelete='restrict')
    booking_id = fields.Many2one(related='line_id.booking_id', store=True, index=True)
    company_id = fields.Many2one(related='line_id.company_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='line_id.warehouse_id', store=True)
    partner_id = fields.Many2one(related='booking_id.partner_id')
    equipment_id = fields.Many2one('gt.rental.equipment', required=True, index=True)
    product_id = fields.Many2one(related='equipment_id.product_id')
    serial = fields.Char(related='equipment_id.lot_id.name')
    source_id = fields.Many2one('gt.rental.booking.line')
    task_id = fields.Many2one('gt.rental.turnaround')
    scheduled = fields.Datetime(related='source_id.return_at')
    returned = fields.Datetime(related='source_id.returned_at')
    expected = fields.Datetime(related='source_id.expected')
    ready = fields.Datetime(related='source_id.ready_at')
    pickup_at = fields.Datetime(index=True)
    return_at = fields.Datetime()
    primary_reason = fields.Char(index=True)
    reasons = fields.Char()
    severity = fields.Selection(LEVELS, index=True)
    state = fields.Selection([('open','Open'), ('ack','Acknowledged'), ('resolved','Resolved')],
                             default='open', index=True)
    projected = fields.Datetime()
    known = fields.Boolean()
    delay = fields.Float('Delay (minutes)', compute='_delay')
    impact = fields.Char()
    detected = fields.Datetime(default=fields.Datetime.now)
    assessed = fields.Datetime()
    owner_id = fields.Many2one('res.users')
    acknowledged_by = fields.Many2one('res.users')
    acknowledged_at = fields.Datetime()
    resolved_by = fields.Many2one('res.users')
    resolved_at = fields.Datetime()
    resolution = fields.Char()
    explanation = fields.Text()
    episode = fields.Integer(default=1)
    pending_notice = fields.Boolean()
    notice_id = fields.Many2one('mail.activity', ondelete='set null')
    history_ids = fields.One2many('gt.rental.event', 'conflict_id')

    _canonical = models.Constraint('UNIQUE(line_id)', 'Duplicate conflict.')
    _reference = models.Constraint('UNIQUE(name)', 'Duplicate reference.')

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if operation != 'read' or self.env.su or domain.is_false():
            return domain
        scope = booking_scope(self.env)
        line = self.env['gt.rental.booking.line']._access_domain('read')
        unit = self.env['gt.rental.equipment']._access_domain('read')
        return (domain & scope & Domain('line_id', 'any', line)
                & Domain('equipment_id', 'any', unit)
                & (Domain('source_id', '=', False) | Domain('source_id', 'any', line & scope)))

    @api.depends('known', 'projected', 'pickup_at')
    def _delay(self):
        for conflict in self:
            conflict.delay = ((conflict.projected-conflict.pickup_at).total_seconds()/60
                              if conflict.known else False)

    def _audit(self, kind, previous=False, reason=False):
        self.equipment_id._event(kind, previous, self.state, self.line_id, self.task_id,
                                 reason=reason or self.impact, conflict=self)

    def _eligible(self, user):
        return (user and user.active and not user.share and self.company_id in user.company_ids
                and user.has_group(MODULE + 'group_manager')
                and self.with_user(user).with_context(allowed_company_ids=self.company_id.ids).has_access('read'))

    def _notify(self):
        previous = self.notice_id.exists()
        if previous and previous.active and previous.res_model == self._name and previous.res_id == self.id:
            previous.action_feedback(feedback=self.resolution or _('Rental risk reassessed'))
        self.notice_id = False
        if self.state == 'resolved':
            self.pending_notice = False
            return
        if not self._eligible(self.owner_id):
            config = self.env['gt.rental.warehouse'].search([('warehouse_id','=',self.warehouse_id.id)])
            users = config.risk_manager_id | self.env.ref(MODULE + 'group_manager').all_user_ids
            self.owner_id = next((u for u in users if self._eligible(u)), False)
            if not self.owner_id:
                return
            self._audit('assigned', reason=self.owner_id.name)
        activity = self.env['mail.activity'].create(dict(
            res_model_id=self.env['ir.model']._get_id(self._name), res_id=self.id,
            activity_type_id=self.env.ref('mail.mail_activity_data_todo').id,
            user_id=self.owner_id.id, date_deadline=fields.Date.today(),
            summary=_("%(booking)s / %(unit)s — %(risk)s", booking=self.booking_id.name,
                      unit=self.equipment_id.reference, risk=self.primary_reason),
            note=_("Pickup %(date)s UTC. %(impact)s. Check alternatives or agree revised dates.",
                   date=self.pickup_at, impact=self.impact)))
        self.write(dict(notice_id=activity.id, pending_notice=False))
        self._audit('notified', reason=str(activity.id))

    def _send(self):
        self.pending_notice = True
        try:
            with self.env.cr.savepoint():
                self._notify()
        except DatabaseError:
            raise
        except Exception:
            _logger.exception("Rental activity deferred for %s", self.id)

    def _resolve(self, kind, reason):
        for c in self.filtered(lambda r: r.state != 'resolved'):
            old = c.state
            c.write(dict(state='resolved', resolution=kind, explanation=reason, resolved_by=self.env.uid,
                         resolved_at=fields.Datetime.now(), assessed=fields.Datetime.now()))
            c._audit('resolved', old, kind + ' — ' + reason)
            c._send()

    def _manage(self, owner=None, reason=False):
        self.ensure_one()
        authorize(self.env, True)
        self.check_access('read')
        serialize(self.equipment_id)
        self.invalidate_recordset()
        c = clean(self).sudo()
        if c.state == 'resolved':
            raise ValidationError(_('Reassess current risk first.'))
        if owner is not None:
            if not c._eligible(owner.sudo()):
                raise ValidationError(_('Select an authorized manager.'))
            if c.owner_id != owner:
                c._audit('assigned', c.owner_id.name, owner.name + ' — ' + reason)
                c.owner_id = owner
                c._send()
        elif c.state == 'open':
            c.write(dict(state='ack', acknowledged_by=self.env.uid, acknowledged_at=fields.Datetime.now()))
            c._audit('acknowledged', 'open')
        return True

    def action_ack(self):
        return self._manage()


class Monitor(models.AbstractModel):
    _inherit = 'gt.rental.planning'

    def _forecast(self, unit, physical, now):
        source, task = unit.allocation_id, unit.task_id
        reasons = []
        eta = False
        if not physical or unit.discrepancy or not unit.active:
            reasons.append('PHYSICAL_STOCK_DISCREPANCY')
        if task and (task.attempt > 1 or task.outcome == 'failed'):
            reasons.append('INSPECTION_FAILURE')
        if unit.hold_reason or unit.readiness == 'hold':
            reasons.append('EQUIPMENT_HOLD')
        uncertain = bool(reasons)
        if unit.readiness == 'rent' and source.picked_at and not source.returned_at:
            overdue = now > source.return_at
            expected = source.expected if source.expected and source.expected > now else False
            if overdue and not expected:
                reasons.append('UNKNOWN_RETURN_ETA')
            else:
                eta = max(expected or source.return_at, source.return_at) + timedelta(minutes=source.minutes)
            if overdue or expected:
                reasons.append('OVERDUE_RETURN' if overdue else 'TURNAROUND_DELAY')
        elif task:
            eta = task.revised or task.estimate
            if eta <= now:
                eta = False
                reasons.append('UNKNOWN_READINESS')
            if source.late_minutes:
                reasons.append('LATE_RETURN')
            reasons.append('TURNAROUND_DELAY')
        elif unit.readiness != 'ready' or not unit.last_ready_at:
            reasons.append('UNKNOWN_READINESS')
        return reasons, False if uncertain else eta

    def _assess(self, units):
        now = fields.Datetime.now()
        positions = self._positions(units, operational=True)
        lines = self.env['gt.rental.booking.line'].search([
            ('equipment_id','in',units.ids), ('booking_id.state','=','confirmed'), ('picked_at','=',False)
        ], order='blocked_start,id').grouped('equipment_id')
        conflicts = self.env['gt.rental.conflict']
        current = conflicts.search([('equipment_id','in',units.ids), '|', ('state','!=','resolved'),
                                    ('pending_notice','=',True)])
        by_line = {c.line_id.id:c for c in conflicts.search([('line_id','in',
                   [l.id for group in lines.values() for l in group])])}
        remaining = set(current.ids)
        units._set(checked_at=now, risk_dirty=False)
        for unit in units:
            source, task = unit.allocation_id, unit.task_id
            reasons, eta = self._forecast(unit, positions[unit.id], now)
            flags = []
            if source.picked_at and not source.returned_at:
                if now > source.return_at:
                    flags.append('overdue')
                if source.expected and source.expected <= now:
                    flags.append('estimate_expired')
            if task and (task.revised or task.estimate) <= now:
                flags.append('preparation_delayed')
            for flag in set(flags) - set((unit.monitor_flags or '').split()):
                unit._event(flag, False, flag, source, task)
            if (unit.monitor_flags or '') != ' '.join(flags):
                unit._set(monitor_flags=' '.join(flags))
            allocations = lines.get(unit, ())
            latest = None
            overlap = set()
            for line in allocations:
                if latest and latest.blocked_end > line.blocked_start:
                    overlap.update([line.id, latest.id])
                if not latest or line.blocked_end > latest.blocked_end:
                    latest = line
            for line in allocations:
                codes = list(reasons) if not eta or eta > line.pickup_at else []
                if line.id in overlap:
                    codes.insert(0, 'RESERVATION_INTEGRITY_CONFLICT')
                if line.return_at <= now:
                    codes.insert(0, 'MISSED_PICKUP')
                c = by_line.get(line.id)
                if not codes:
                    if c and c.state != 'resolved':
                        kind = ('Verified reconciliation' if 'PHYSICAL_STOCK_DISCREPANCY' in c.reasons
                                else 'Forecast improved' if eta else 'Availability recovered')
                        c._resolve(kind,
                                   _('No remaining conflict at reassessment.'))
                    continue
                known = bool(eta and eta > line.pickup_at)
                delay = (eta-line.pickup_at).total_seconds()/60 if known else 0
                hours = (line.pickup_at-now).total_seconds()/3600
                level = '1' if hours <= 4 or known and eta >= line.return_at else (
                    '2' if hours <= 24 or not known or unit.readiness == 'rent' else '3')
                vals = dict(equipment_id=unit.id, source_id=source.id, task_id=task.id,
                            pickup_at=line.pickup_at, return_at=line.return_at, assessed=now,
                            primary_reason=codes[0], reasons=', '.join(codes), severity=level,
                            projected=eta if known else False, known=known,
                            impact=(_("%s minutes expected delay", round(delay, 2)) if known else
                                    _(UNKNOWN) if 'UNKNOWN_RETURN_ETA' in codes else _('Unknown — verify availability')))
                if not c:
                    c = conflicts.create(dict(vals, line_id=line.id))
                    c._audit('detected')
                    c._send()
                    continue
                remaining.discard(c.id)
                old = '%s / %s / %s' % (c.severity, c.reasons, c.impact)
                reopened = c.state == 'resolved'
                worsening = level < c.severity or c.known and not known or delay > c.delay
                notify = reopened or c.pending_notice or not c._eligible(c.owner_id) or (
                    level == '1' and c.severity != level or c.state == 'ack' and
                    (worsening or bool(set(codes) - set(c.reasons.split(', ')))))
                if reopened:
                    vals.update(state='open', episode=c.episode+1, acknowledged_at=False, acknowledged_by=False,
                                resolution=False, resolved_at=False, resolved_by=False, explanation=False)
                c.write(vals)
                if reopened or old != '%s / %s / %s' % (level, c.reasons, c.impact):
                    c._audit('reopened' if reopened else 'escalated' if worsening else 'updated', old)
                if notify:
                    c._send()
        for c in conflicts.browse(sorted(remaining)):
            if c.state != 'resolved':
                c._resolve('Availability recovered', _('Allocation no longer outstanding.'))
            elif c.pending_notice:
                c._send()

    def _monitor(self, limit=100):
        equipment = self.env['gt.rental.equipment'].with_context(active_test=False)
        domain = ['|', ('risk_dirty','=',True), '&', ('enrolled','=',True),
                  '|', ('checked_at','=',False), ('checked_at','<=',fields.Datetime.now()-timedelta(minutes=14))]
        batch = equipment.search(domain, order='risk_dirty desc, checked_at asc, id', limit=limit)
        serialize(batch)
        self._assess(batch)
        return len(batch)

    def _cron_monitor(self):
        while True:
            processed = self._monitor()
            remaining = int(processed == 100)
            if not self.env['ir.cron']._commit_progress(processed, remaining=remaining) or not remaining:
                break


class RiskUnit(models.Model):
    _inherit = 'gt.rental.equipment'

    risk_dirty = fields.Boolean(index=True, readonly=True)
    checked_at = fields.Datetime(index=True, readonly=True)
    monitor_flags = fields.Char(readonly=True)

    def _reassess(self):
        if not self:
            return
        self._set(risk_dirty=True)
        try:
            with self.env.cr.savepoint():
                clean(self.env['gt.rental.planning']).sudo()._assess(clean(self).sudo())
        except DatabaseError:
            raise
        except Exception:
            _logger.exception("Rental assessment deferred for %s", self.ids)


class RiskWarehouse(models.Model):
    _inherit = 'gt.rental.warehouse'

    risk_manager_id = fields.Many2one('res.users', check_company=True)


class RiskEvent(models.Model):
    _inherit = 'gt.rental.event'

    conflict_id = fields.Many2one('gt.rental.conflict', index=True, ondelete='restrict')

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if operation != 'read' or self.env.su or domain.is_false():
            return domain
        return domain & (Domain('booking_id', '=', False) | booking_scope(self.env))
