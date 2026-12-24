from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .booking import Booking, Allocation
from .operations import clean, explain, window
from .planning import authorize, serialize
from .risk import LEVELS, booking_scope


class Revision(models.Model):
    _name = 'gt.rental.booking.revision'
    _description = 'Reservation revision'
    _order = 'id desc'
    _rec_name = 'booking_id'

    booking_id = fields.Many2one('gt.rental.booking', required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='booking_id.company_id', store=True, index=True)
    number = fields.Integer(required=True)
    kind = fields.Char(required=True)
    before = fields.Json(required=True)
    after = fields.Json(required=True)
    previous_equipment = fields.Text(compute='_commitment_summary')
    revised_equipment = fields.Text(compute='_commitment_summary')
    previous_pickup = fields.Datetime()
    previous_return = fields.Datetime()
    pickup_at = fields.Datetime()
    return_at = fields.Datetime()
    reason = fields.Text(required=True)
    communication = fields.Text()
    agreed = fields.Boolean()
    conflict_ids = fields.Many2many('gt.rental.conflict')
    actor_id = fields.Many2one('res.users', required=True)
    at = fields.Datetime(default=fields.Datetime.now)
    _number = models.Constraint('UNIQUE(booking_id,number)', 'Duplicate revision.')

    @api.depends('before', 'after')
    @api.depends_context('lang')
    def _commitment_summary(self):
        def describe(snapshot):
            rows = []
            for item in (snapshot or {}).get('allocations', []):
                policy = (item.get('snapshot') or {}).get('policy') or {}
                rows.append(self.env._(
                    "%(reference)s · Serial %(serial)s · Preparation %(minutes)s min",
                    reference=item.get('reference') or '—', serial=item.get('serial') or '—',
                    minutes=policy.get('minutes', '—')))
            return '\n'.join(rows)

        for revision in self:
            revision.previous_equipment = describe(revision.before)
            revision.revised_equipment = describe(revision.after)

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if operation != 'read' or self.env.su or domain.is_false():
            return domain
        return domain & booking_scope(self.env)


class ForecastLine(models.Model):
    _inherit = 'gt.rental.booking.line'

    expected = fields.Datetime(copy=False, readonly=True)
    overdue_minutes = fields.Float(compute='_elapsed')
    risk_ids = fields.One2many('gt.rental.conflict', 'line_id', string='Allocation conflicts')
    risk = fields.Char(compute='_elapsed')

    def _elapsed(self):
        now = fields.Datetime.now()
        for line in self:
            line.overdue_minutes = (max(0, (now-line.return_at).total_seconds()/60)
                                    if line.picked_at and not line.returned_at else 0)
            line.risk = line.risk_ids.filtered(lambda c: c.state != 'resolved').primary_reason

    def _alternatives(self, selected=None):
        self.ensure_one()
        self.check_access('read')
        b = self.booking_id
        units = self.env['gt.rental.equipment']
        if b.state != 'confirmed' or b.return_at <= fields.Datetime.now():
            return units
        domain = [('company_id','=',b.company_id.id), ('warehouse_id','=',b.warehouse_id.id),
                  ('product_id','=',self.product_id.id), ('id','not in',b.line_ids.equipment_id.ids),
                  ('active','=',True), ('enrolled','=',True), ('readiness','!=','unverified')]
        if selected is not None:
            domain.append(('id','=',selected.id))
        units = units.search(domain)
        plans = self.env['gt.rental.planning']._evaluate(units, b.pickup_at, b.return_at)
        return units.filtered(lambda u: plans[u.id]['code'] == 'AVAILABLE' and u.last_ready_at or
                              plans[u.id]['code'] == 'CONDITIONAL' and b.pickup_at > fields.Datetime.now()
                              and (u.task_id.line_id or u.allocation_id.picked_at))


class ForecastTask(models.Model):
    _inherit = 'gt.rental.turnaround'

    proposed = fields.Datetime()
    revised = fields.Datetime()
    deadline = fields.Datetime(compute='_next_pickup')

    def _next_pickup(self):
        for task in self:
            task.deadline = self.env['gt.rental.booking.line'].search([
                ('equipment_id','=',task.equipment_id.id), ('booking_id.state','=','confirmed')],
                order='pickup_at', limit=1).pickup_at


class Commitment(models.Model):
    _inherit = 'gt.rental.booking'

    revision_ids = fields.One2many('gt.rental.booking.revision', 'booking_id')
    conflict_ids = fields.One2many('gt.rental.conflict', 'booking_id')
    affected = fields.Integer(compute='_risks')
    severity = fields.Selection(LEVELS, compute='_risks')
    risk = fields.Char(compute='_risks')

    @api.depends('conflict_ids.state','conflict_ids.severity','conflict_ids.primary_reason')
    def _risks(self):
        for b in self:
            active = b.conflict_ids.filtered(lambda c: c.state != 'resolved').sorted('severity')
            b.affected = len(active)
            b.severity = active[:1].severity
            b.risk = active[:1].primary_reason

    def action_revisions(self):
        return window('gt.rental.booking.revision', _('Revisions'), [('booking_id','=',self.id)])

    def action_conflicts(self):
        return window('gt.rental.conflict', _('Conflicts'), [('booking_id','=',self.id)])

    def _snapshot(self):
        return dict(pickup=str(self.pickup_at), stop=str(self.return_at), state=self.state,
                    allocations=[dict(line=l.id, equipment=l.equipment_id.id, reference=l.equipment_id.reference,
                                      serial=l.serial, end=str(l.blocked_end), snapshot=l.snapshot)
                                 for l in self.line_ids])

    def _record_change(self, before, kind, reason, targets, agreed=False, notes=False):
        conflicts = targets.risk_ids.filtered(lambda c:c.state != 'resolved')
        clean(self.env['gt.rental.booking.revision']).sudo().create(dict(
            booking_id=self.id, number=len(self.sudo().revision_ids)+1, actor_id=self.env.uid, kind=kind,
            before=before, after=self._snapshot(), previous_pickup=before['pickup'], previous_return=before['stop'],
            pickup_at=self.pickup_at, return_at=self.return_at, reason=reason, agreed=agreed, communication=notes,
            conflict_ids=[Command.set(conflicts.ids)]))
        for line in targets:
            line.equipment_id._event(kind, before['state'], self.state, line, reason=reason)
        clean(conflicts).sudo()._resolve(kind, reason)

    def _revise(self, wizard):
        self.ensure_one()
        authorize(self.env, True)
        self.check_access('write')
        serialize(self)
        lines = self.line_ids
        units = lines.equipment_id
        new = wizard.replacement_id if wizard.mode == 'replace' else units.browse()
        serialize(units | new)
        lines.invalidate_recordset()
        self._validate_booking()
        now = fields.Datetime.now()
        if (self.state != 'confirmed' or not lines or lines.pickup_ml_id or any(lines.mapped('picked_at'))
                or wizard.original_pickup != self.pickup_at or wizard.original_return != self.return_at
                or wizard.version != len(self.sudo().revision_ids)):
            raise ValidationError(_('Reopen this action on the current uncollected reservation.'))
        before = self._snapshot()
        plan = self.env['gt.rental.planning']
        start, stop = self.pickup_at, self.return_at
        targets = lines
        if wizard.mode == 'noshow':
            if (stop > now or any(u.allocation_id or u.task_id or u.discrepancy or u.readiness != 'ready'
                                  or not u.last_ready_at for u in units)
                    or not all(plan._positions(units).values())
                    or self.env['stock.move.line'].sudo().search_count([
                        ('lot_id','in',units.lot_id.ids), ('state','not in',['cancel','done'])])
                    or self.env['stock.picking'].sudo().search_count([
                        ('company_id','=',self.company_id.id), ('origin','=',self.name), ('state','!=','cancel')])):
                raise ValidationError(_('Verify expiry, stock and absence of pickup operations.'))
            super(Booking, self).write(dict(state='cancelled', cancelled_by=self.env.uid,
                                          cancelled_at=now, cancellation_reason=wizard.reason))
            kind = 'Booking expired without pickup'
        else:
            if stop <= now:
                raise ValidationError(_('Review the missed pickup.'))
            if wizard.mode == 'replace':
                targets = wizard.line_id
                if (not targets or targets not in lines or not new or new not in targets._alternatives(new)):
                    raise ValidationError(_('Choose an eligible replacement for this allocation.'))
                kind = 'Equipment replaced'
                results = plan._evaluate(new, start, stop)
                super(Allocation, targets).write(dict(equipment_id=new.id))
            else:
                start, stop = wizard.start, wizard.stop
                if (not wizard.agreed or not start or start < now or (start,stop)==(self.pickup_at,self.return_at)
                        or any(u.readiness == 'unverified' for u in units)):
                    raise ValidationError(_('Verify agreement, equipment and revised future period.'))
                kind = 'Booking rescheduled'
                results = plan._evaluate(units, start, stop, exclude=lines.ids)
                super(Booking, self).write(dict(pickup_at=start, return_at=stop))
            for line in targets:
                result = results[line.equipment_id.id]
                if result['code'] not in ('AVAILABLE','CONDITIONAL') or (
                        result['code']=='CONDITIONAL' and start <= now):
                    raise ValidationError(_('%(unit)s — %(reason)s', unit=result['reference'], reason=result['reason']))
                line._commit_plan(result, now)
        self._record_change(before, kind, wizard.reason, targets, wizard.agreed, wizard.notes)
        (units | new)._reassess()
        return True


class Decision(models.TransientModel):
    _name = 'gt.rental.decision'
    _description = 'Review rental commitment'

    mode = fields.Selection([('replace','Replacement'), ('move','Reschedule'), ('noshow','No-show'),
                             ('expected','Expected return'), ('propose','Propose readiness'),
                             ('publish','Publish readiness'), ('assign','Assign conflict')], required=True)
    booking_id = fields.Many2one('gt.rental.booking')
    line_id = fields.Many2one('gt.rental.booking.line')
    task_id = fields.Many2one('gt.rental.turnaround')
    conflict_id = fields.Many2one('gt.rental.conflict')
    owner_id = fields.Many2one('res.users')
    original_pickup = fields.Datetime()
    original_return = fields.Datetime()
    version = fields.Integer()
    start = fields.Datetime('New pickup')
    stop = fields.Datetime('New return')
    estimate = fields.Datetime()
    proposed = fields.Datetime(related='task_id.proposed', compute_sudo=False)
    source = fields.Char()
    equipment_id = fields.Many2one(related='line_id.equipment_id', compute_sudo=False)
    product_id = fields.Many2one(related='line_id.product_id', compute_sudo=False)
    risk = fields.Char(related='line_id.risk', compute_sudo=False)
    alternatives = fields.Many2many('gt.rental.equipment', compute='_suggest')
    replacement_id = fields.Many2one('gt.rental.equipment')
    reason = fields.Text(required=True)
    agreed = fields.Boolean('Customer agreed to the revised period')
    notes = fields.Text('Communication reference or notes')

    @api.model
    def default_get(self, names):
        vals = super().default_get(names)
        b = self.env['gt.rental.booking'].browse(vals.get('booking_id'))
        if b:
            b.check_access('read')
            vals.update(original_pickup=b.pickup_at, original_return=b.return_at)
            if self.env['gt.rental.booking.revision'].has_access('read'):
                vals['version'] = len(b.revision_ids)
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            records = super().create(vals_list)
            records._check_scope()
            return records

    def write(self, values):
        with self.env.cr.savepoint():
            result = super().write(values)
            self._check_scope()
            return result

    def _check_scope(self):
        for w in self:
            for record in (w.booking_id,w.line_id,w.task_id,w.conflict_id,w.replacement_id):
                record.check_access('read')
                if record and record.company_id not in self.env.companies:
                    raise AccessError(_('Select an enabled company.'))
            if w.line_id and w.line_id.booking_id != w.booking_id:
                raise ValidationError(_('Select an allocation from this booking.'))
            if w.conflict_id and w.conflict_id.line_id != w.line_id:
                raise ValidationError(_('Select the affected allocation.'))
            if w.task_id and w.booking_id and w.task_id.booking_id != w.booking_id:
                raise ValidationError(_('Select a task from the current booking.'))
            if w.replacement_id and w.replacement_id.company_id != w.booking_id.company_id:
                raise ValidationError(_('Select equipment from this company.'))

    @api.depends('line_id','mode')
    def _suggest(self):
        for w in self:
            w.alternatives = w.line_id._alternatives() if w.line_id and w.mode == 'replace' else False

    def action_apply(self):
        self.ensure_one()
        self.check_access('read')
        self._check_scope()
        explain(self.env, self.reason)
        if self.mode != 'propose':
            authorize(self.env, True)
        with self.env.cr.savepoint():
            if self.mode == 'assign':
                if not self.conflict_id or not self.owner_id:
                    raise ValidationError(_('Select a conflict and a manager.'))
                self.owner_id.check_access('read')
                return self.conflict_id._manage(self.owner_id, self.reason)
            if self.mode in ('replace','move','noshow'):
                if not self.booking_id:
                    raise ValidationError(_('Select a booking.'))
                return clean(self.booking_id)._revise(self)
            line, task = self.line_id, self.task_id
            if self.mode == 'expected':
                if not line:
                    raise ValidationError(_('Select an issued allocation.'))
                line.check_access('read')
                serialize(line.booking_id)
                unit = line.equipment_id
                serialize(unit)
                line.invalidate_recordset()
                line._validate_units()
                if (not self.source or not self.source.strip() or line.execution != 'rent'
                        or unit.allocation_id != line or unit.readiness != 'rent' or unit.discrepancy
                        or not unit.consistent):
                    raise ValidationError(_('Verify actual custody and estimate source.'))
                old = line.expected or line.return_at
                super(Allocation, line.sudo()).write(dict(expected=self.estimate))
                task = None
            else:
                if not task:
                    raise ValidationError(_('Select a turnaround task.'))
                publish = self.mode == 'publish'
                task._lock(('pending','work','verify'), publish)
                unit, line = task.equipment_id, task.line_id
                old = (task.revised if publish else task.proposed) or task.estimate
                clean(task).sudo().write({'revised' if publish else 'proposed':self.estimate})
            if not self.estimate or self.estimate <= fields.Datetime.now():
                raise ValidationError(_('Provide a future estimate.'))
            if self.mode == 'expected':
                self.env['gt.rental.planning']._end(fields.Datetime.now(), self.estimate, line.minutes)
            unit._event(self.mode, str(old), str(self.estimate), line, task,
                        reason=' / '.join(filter(None,[self.source,self.reason,self.notes])))
            unit._reassess()
        return True
