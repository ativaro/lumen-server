-- Appointments are steps like every other change (`acts`): the calendar becomes one of their areas. Additive.
ALTER TABLE acts DROP CONSTRAINT acts_area_check,
 ADD CONSTRAINT acts_area_check CHECK(area IN ('household','mail','tasks','notes','files','calendar'));
