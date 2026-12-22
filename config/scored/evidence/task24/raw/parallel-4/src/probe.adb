package body Probe with SPARK_Mode is
   Body_Value : Small := Small (Seed);

   procedure Good (Value : in out Integer) is
   begin
      Value := Value + 1;
   end Good;

   procedure Bad (Value : in out Integer) is
   begin
      Value := Value + 1;
   end Bad;

   procedure Touch_State (Value : Integer) is
   begin
      State := Value;
   end Touch_State;
begin
   Body_Value := Small (Seed);
end Probe;
